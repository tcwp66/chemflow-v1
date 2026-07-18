"""Deterministic dual-OCSR candidate generation after the crop quality gate."""

from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops, ImageFilter

from chem_workflow.interfaces.base_module import ModuleExecution
from chem_workflow.io import atomic_write_json, load_json, sha256_file, sha256_value
from chem_workflow.modules.ocsr.adapters import (
    DecimerImageTransformerAdapter,
    DisabledOcsrAdapter,
    MolScribeAdapter,
    OcsrAdapter,
    OcsrModelResult,
    adapter_fingerprint,
)
from chem_workflow.modules.ocsr.contract import OcsrModule
from chem_workflow.statuses.common import ModuleStatus

OCSR_VERSION = "dual-ocsr-candidate-adapter-1.0.2"
_MODEL_ORDER = ("MolScribe", "DECIMER_IMAGE_TRANSFORMER")


@dataclass(frozen=True)
class OcsrSettings:
    structure_segments_path: Path
    crop_qc_path: Path
    segment_ids: tuple[str, ...] = ()
    molscribe_variants: tuple[str, ...] = ("RGB", "GRAY", "DENOISE")
    decimer_variants: tuple[str, ...] = ("RGB",)
    max_segment_workers: int = 1
    parallel_models: bool = True
    model_timeout_seconds: int = 180
    retry_count: int = 1

    def __post_init__(self) -> None:
        allowed = {"RGB", "GRAY", "DENOISE"}
        if not self.molscribe_variants or not self.decimer_variants:
            raise ValueError("Each OCSR model must have at least one preprocessing variant.")
        if any(item not in allowed for item in self.molscribe_variants + self.decimer_variants):
            raise ValueError("OCSR variants must be RGB, GRAY, or DENOISE.")
        if self.max_segment_workers < 1:
            raise ValueError("max_segment_workers must be at least one.")
        if self.model_timeout_seconds < 1:
            raise ValueError("model_timeout_seconds must be positive.")
        if self.retry_count < 0 or self.retry_count > 1:
            raise ValueError("retry_count must be 0 or 1; unbounded retries are forbidden.")


class DualOcsrCandidateGenerator(OcsrModule):
    """Runs declared OCSR engines without selecting or repairing a candidate."""

    def __init__(
        self,
        settings: OcsrSettings,
        *,
        molscribe_adapter: OcsrAdapter | None = None,
        decimer_adapter: OcsrAdapter | None = None,
    ) -> None:
        self.settings = settings
        self.molscribe_adapter = molscribe_adapter or DisabledOcsrAdapter("MolScribe")
        self.decimer_adapter = decimer_adapter or DisabledOcsrAdapter("DECIMER_IMAGE_TRANSFORMER")

    def execute(self, context, inputs: dict[str, dict[str, Any]]) -> ModuleExecution:
        del inputs  # This CLI-facing adapter is intentionally driven by public JSON files only.
        segments_path = self.settings.structure_segments_path.resolve()
        crop_qc_path = self.settings.crop_qc_path.resolve()
        segments_data = _read_public_data(segments_path)
        qc_data = _read_public_data(crop_qc_path)
        if str(segments_data.get("document_id")) != str(qc_data.get("document_id")):
            raise ValueError("structure_segments.json and crop_qc.json refer to different document_id values.")
        raw_segments = segments_data.get("segments")
        raw_crops = qc_data.get("crops")
        if not isinstance(raw_segments, list) or not isinstance(raw_crops, list):
            raise ValueError("Public structure_segments.json and crop_qc.json must contain segment/crop arrays.")
        segment_by_id = {str(item.get("segment_id")): item for item in raw_segments if isinstance(item, dict) and isinstance(item.get("segment_id"), str)}
        crops = [item for item in raw_crops if isinstance(item, dict) and isinstance(item.get("segment_id"), str)]
        if self.settings.segment_ids:
            requested = set(self.settings.segment_ids)
            crops = [item for item in crops if str(item["segment_id"]) in requested]
        crops.sort(key=lambda item: str(item["segment_id"]))

        context.prepare()
        artifact_dir = context.artifact_dir / "ocsr"
        output_path = artifact_dir / "ocsr_candidates.json"
        checkpoint_dir = artifact_dir / "segment_checkpoints"
        preprocess_dir = artifact_dir / "preprocessed"
        adapter_config = {
            "MolScribe": self.molscribe_adapter.provenance_config(),
            "DECIMER_IMAGE_TRANSFORMER": self.decimer_adapter.provenance_config(),
        }
        execution_config = {
            "molscribe_variants": list(self.settings.molscribe_variants),
            "decimer_variants": list(self.settings.decimer_variants),
            "max_segment_workers": self.settings.max_segment_workers,
            "parallel_models": self.settings.parallel_models,
            "model_timeout_seconds": self.settings.model_timeout_seconds,
            "retry_count": self.settings.retry_count,
            "adapters": adapter_config,
        }

        def work(crop: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
            return self._process_crop(
                crop=crop,
                segment=segment_by_id.get(str(crop["segment_id"])),
                checkpoint_dir=checkpoint_dir,
                preprocess_dir=preprocess_dir,
                execution_config=execution_config,
            )

        results: list[tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]] = []
        if self.settings.max_segment_workers == 1:
            results = [work(crop) for crop in crops]
        else:
            with ThreadPoolExecutor(max_workers=self.settings.max_segment_workers, thread_name_prefix="ocsr-segment") as executor:
                futures = {executor.submit(work, crop): str(crop["segment_id"]) for crop in crops}
                for future in as_completed(futures):
                    results.append(future.result())
        results.sort(key=lambda value: value[0]["segment_id"])
        targets = [value[0] for value in results]
        provenance = [entry for _, entries, _ in results for entry in entries]
        issues = [entry for _, _, entries in results for entry in entries]
        summary = Counter()
        for target in targets:
            summary[str(target["input_status"])] += 1
            summary[str(target["aggregate_status"])] += 1
            for model_status in target["model_statuses"]:
                summary[str(model_status)] += 1
        all_eligible = [target for target in targets if target["input_status"] == "OCSR_INPUT_ACCEPTED"]
        all_dual = bool(all_eligible) and all(target["aggregate_status"] == "DUAL_CANDIDATES_AVAILABLE" for target in all_eligible)
        if not all_eligible:
            document_status = "NO_ELIGIBLE_CROPS"
            module_status = ModuleStatus.NO_DATA
        elif all_dual and len(all_eligible) == len(targets):
            document_status = "DUAL_CANDIDATES_AVAILABLE"
            module_status = ModuleStatus.SUCCESS
        elif all(target["aggregate_status"] == "OCSR_FAILED" for target in all_eligible):
            document_status = "OCSR_FAILED"
            module_status = ModuleStatus.REVIEW_REQUIRED
        else:
            document_status = "PARTIAL" if any(target["aggregate_status"] in {"DUAL_CANDIDATES_AVAILABLE", "SINGLE_CANDIDATE_AVAILABLE"} for target in all_eligible) else "REVIEW_REQUIRED"
            module_status = ModuleStatus.REVIEW_REQUIRED
        data = {
            "document_id": str(segments_data["document_id"]),
            "source_segments_path": str(segments_path),
            "source_crop_qc_path": str(crop_qc_path),
            "ocsr_output_path": str(output_path.resolve()),
            "ocsr_version": OCSR_VERSION,
            "execution_config": execution_config,
            "targets": targets,
            "status_summary": dict(sorted(summary.items())),
            "document_status": document_status,
        }
        atomic_write_json(output_path, data)
        return ModuleExecution(
            status=module_status,
            data=data,
            provenance=provenance,
            issues=issues,
            metrics={
                "target_count": len(targets),
                "eligible_count": len(all_eligible),
                "dual_candidate_count": sum(target["aggregate_status"] == "DUAL_CANDIDATES_AVAILABLE" for target in targets),
                "single_candidate_count": sum(target["aggregate_status"] == "SINGLE_CANDIDATE_AVAILABLE" for target in targets),
                "failed_count": sum(target["aggregate_status"] == "OCSR_FAILED" for target in targets),
                "checkpoint_hit_count": sum(target["checkpoint_status"] == "HIT" for target in targets),
            },
        )

    def _process_crop(
        self,
        *,
        crop: dict[str, Any],
        segment: dict[str, Any] | None,
        checkpoint_dir: Path,
        preprocess_dir: Path,
        execution_config: dict[str, Any],
    ) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
        segment_id = str(crop["segment_id"])
        base = _target_base(crop, segment)
        gate_reason = _crop_gate_reason(crop)
        if gate_reason is not None:
            base.update(
                {
                    "input_status": "SKIPPED_CROP_GATE",
                    "input_rejection_reason": gate_reason,
                    "aggregate_status": "SKIPPED_CROP_GATE",
                    "checkpoint_status": "NOT_APPLICABLE",
                }
            )
            return base, [], []
        if segment is None:
            return _reject(base, "SEGMENT_ID_NOT_FOUND"), [], [_issue(segment_id, "OCSR_INPUT_REJECTED", "crop_qc.json references an unknown segment_id.")]
        input_path, reason = _validate_selected_crop(crop, segment)
        if input_path is None:
            return _reject(base, reason or "OCSR_INPUT_INVALID"), [], [_issue(segment_id, "OCSR_INPUT_REJECTED", f"OCSR input rejected: {reason or 'invalid crop'}.")]
        try:
            image_hash, width, height = _inspect_image(input_path)
        except ValueError as exc:
            return _reject(base, str(exc)), [], [_issue(segment_id, "OCSR_INPUT_REJECTED", f"OCSR input rejected: {exc}.")]
        base.update({"selected_crop_path": str(input_path), "input_image_hash": image_hash, "input_status": "OCSR_INPUT_ACCEPTED"})
        fingerprint = sha256_value(
            {
                "segment_id": segment_id,
                "input_image_hash": image_hash,
                "image_size": [width, height],
                "molscribe_variants": execution_config["molscribe_variants"],
                "decimer_variants": execution_config["decimer_variants"],
                "molscribe_adapter": adapter_fingerprint(self.molscribe_adapter),
                "decimer_adapter": adapter_fingerprint(self.decimer_adapter),
            }
        )
        cache_path = checkpoint_dir / f"{_safe_component(segment_id)}.json"
        cached = _load_matching_cache(cache_path, fingerprint)
        cached_candidates = {
            str(item.get("candidate_id")): item
            for item in (cached.get("candidates", []) if cached else [])
            if isinstance(item, dict) and item.get("status") == "SUCCESS"
        }
        requested = self._requested_candidates(segment_id)
        missing = [item for item in requested if item["candidate_id"] not in cached_candidates]
        candidates: list[dict[str, Any]] = [dict(cached_candidates[item["candidate_id"]]) for item in requested if item["candidate_id"] in cached_candidates]
        issues: list[dict[str, Any]] = []
        if missing:
            variant_paths = _prepare_variants(input_path, preprocess_dir / _safe_component(segment_id), {item["preprocess_variant"] for item in missing})
            calls = []
            for spec in missing:
                calls.append((spec, variant_paths[spec["preprocess_variant"]]))
            if self.settings.parallel_models and len(calls) > 1:
                with ThreadPoolExecutor(max_workers=min(2, len(calls)), thread_name_prefix="ocsr-model") as executor:
                    futures = {executor.submit(self._run_candidate, spec, path, segment_id): spec for spec, path in calls}
                    for future in as_completed(futures):
                        candidates.append(future.result())
            else:
                candidates.extend(self._run_candidate(spec, path, segment_id) for spec, path in calls)
        candidates.sort(key=lambda value: (value["model_name"], value["preprocess_variant"], value["candidate_id"]))
        model_statuses = _model_statuses(candidates)
        aggregate, raw_match, compare = _aggregate(candidates)
        base.update(
            {
                "candidates": candidates,
                "model_statuses": model_statuses,
                "raw_string_match": raw_match,
                "output_comparison_status": compare,
                "aggregate_status": aggregate,
                "checkpoint_status": "HIT" if cached is not None and not missing else "MISS",
            }
        )
        for candidate in candidates:
            if candidate["status"] != "SUCCESS":
                issues.append(
                    _issue(
                        segment_id,
                        str(candidate["error_code"] or "MODEL_INFERENCE_FAILED"),
                        str(candidate["error_message"] or "OCSR model failed."),
                    )
                )
        input_evidence_id = f"ocsr-input-{sha256_value({'segment_id': segment_id, 'hash': image_hash})[:16]}"
        base["provenance_ids"] = list(dict.fromkeys([*base["provenance_ids"], input_evidence_id, *(str(item["provenance_id"]) for item in candidates)]))
        provenance = [
            {
                "evidence_id": input_evidence_id,
                "producer": self.stage_id,
                "source_type": "CROP_QC_SELECTED_STRUCTURE_CROP",
                "source_ref": str(input_path),
                "source_hash": image_hash,
                "page": segment.get("page_number") if isinstance(segment.get("page_number"), int) else None,
                "bbox": segment.get("bbox_page") if isinstance(segment.get("bbox_page"), list) else None,
                "field_paths": ["data.targets"],
                "notes": "Only the release_to_ocsr selected structure crop was supplied to candidate OCSR models.",
            }
        ]
        for candidate in candidates:
            adapter = self.molscribe_adapter if candidate["model_name"] == "MolScribe" else self.decimer_adapter
            metadata = adapter.provenance_config()
            source_ref = metadata.get("checkpoint_path") or metadata.get("endpoint") or json_safe_command(metadata.get("command"))
            provenance.append(
                {
                    "evidence_id": candidate["provenance_id"],
                    "producer": self.stage_id,
                    "source_type": "OCSR_MODEL_RAW_OUTPUT",
                    "source_ref": str(source_ref or candidate["model_name"]),
                    "source_hash": candidate["input_image_hash"],
                    "page": segment.get("page_number") if isinstance(segment.get("page_number"), int) else None,
                    "bbox": segment.get("bbox_page") if isinstance(segment.get("bbox_page"), list) else None,
                    "field_paths": [f"data.targets.{segment_id}.candidates.{candidate['candidate_id']}"],
                    "notes": f"{candidate['model_name']} {candidate['preprocess_variant']} returned status {candidate['status']}; raw output is retained without chemical repair or selection.",
                }
            )
        atomic_write_json(cache_path, {"cache_version": 3, "fingerprint": fingerprint, "candidates": candidates})
        return base, provenance, issues

    def _requested_candidates(self, segment_id: str) -> list[dict[str, Any]]:
        values: list[dict[str, Any]] = []
        for model_name, adapter, variants in (
            ("MolScribe", self.molscribe_adapter, self.settings.molscribe_variants),
            ("DECIMER_IMAGE_TRANSFORMER", self.decimer_adapter, self.settings.decimer_variants),
        ):
            metadata = adapter.provenance_config()
            for variant in variants:
                values.append(
                    {
                        "candidate_id": f"{segment_id}:{model_name}:{variant}",
                        "model_name": model_name,
                        "adapter": adapter,
                        "preprocess_variant": variant,
                        "model_version": metadata.get("model_version"),
                        "checkpoint_path": metadata.get("checkpoint_path"),
                        "checkpoint_hash": metadata.get("checkpoint_hash"),
                    }
                )
        return values

    def _run_candidate(self, spec: dict[str, Any], image_path: Path, segment_id: str) -> dict[str, Any]:
        adapter = spec["adapter"]
        attempts = 0
        result: OcsrModelResult | None = None
        for attempts in range(1, self.settings.retry_count + 2):
            result = adapter.run(image_path, str(spec["preprocess_variant"]), {"request_id": str(spec["candidate_id"]), "segment_id": segment_id})
            if result.status == "SUCCESS" or result.status == "TIMEOUT":
                break
        assert result is not None
        return {
            "candidate_id": spec["candidate_id"],
            "provenance_id": f"ocsr-candidate-{sha256_value({'candidate_id': spec['candidate_id'], 'image_hash': sha256_file(image_path), 'model_hash': spec['checkpoint_hash']})[:16]}",
            "model_name": spec["model_name"],
            "model_version": result.model_version if result.model_version is not None else spec["model_version"],
            "checkpoint_path": spec["checkpoint_path"],
            "checkpoint_hash": spec["checkpoint_hash"],
            "preprocess_variant": spec["preprocess_variant"],
            "input_image_path": str(image_path.resolve()),
            "input_image_hash": sha256_file(image_path),
            "raw_smiles": result.raw_smiles,
            "model_confidence": result.confidence,
            "status": result.status,
            "runtime_seconds": result.runtime_seconds,
            "error_code": result.error_code,
            "error_message": result.error_message,
            "attempt_count": attempts,
        }


def _read_public_data(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise ValueError(f"Input JSON does not exist: {path}")
    value = load_json(path)
    if not isinstance(value, dict):
        raise ValueError(f"Input JSON must be an object: {path}")
    data = value.get("data", value)
    if not isinstance(data, dict):
        raise ValueError(f"Input JSON has no object data payload: {path}")
    return data


def _target_base(crop: dict[str, Any], segment: dict[str, Any] | None) -> dict[str, Any]:
    segment_id = str(crop["segment_id"])
    return {
        "target_id": segment_id,
        "segment_id": segment_id,
        "figure_object_id": segment.get("figure_object_id") if segment else None,
        "reaction_id": segment.get("reaction_id") if segment else None,
        "reaction_role": segment.get("reaction_role") if segment and segment.get("reaction_role") in {"reactant", "product", "unknown"} else "unknown",
        "compound_label": segment.get("compound_label") if segment else None,
        "selected_crop_path": crop.get("selected_crop_path") if isinstance(crop.get("selected_crop_path"), str) else None,
        "input_image_hash": None,
        "input_status": "OCSR_INPUT_REJECTED",
        "input_rejection_reason": None,
        "candidates": [],
        "model_statuses": [],
        "raw_string_match": None,
        "output_comparison_status": "NOT_COMPARED",
        "aggregate_status": "OCSR_INPUT_REJECTED",
        "checkpoint_status": "NOT_APPLICABLE",
        "provenance_ids": list(crop.get("provenance_ids") or [f"ocsr-{_safe_component(segment_id)}"]),
    }


def _crop_gate_reason(crop: dict[str, Any]) -> str | None:
    if crop.get("release_to_ocsr") is not True:
        return "RELEASE_TO_OCSR_FALSE"
    if crop.get("status") != "CROP_PASS":
        return f"CROP_STATUS_{crop.get('status') or 'UNKNOWN'}"
    if crop.get("special_type") in {"GENERIC_SCAFFOLD", "OPEN_FRAGMENT"}:
        return f"SPECIAL_TYPE_{crop['special_type']}"
    return None


def _validate_selected_crop(crop: dict[str, Any], segment: dict[str, Any]) -> tuple[Path | None, str | None]:
    value = crop.get("selected_crop_path")
    if not isinstance(value, str) or not value.strip():
        return None, "SELECTED_CROP_PATH_MISSING"
    path = Path(value).resolve()
    if not path.is_file():
        return None, "SELECTED_CROP_PATH_NOT_FOUND"
    allowed = {str(Path(str(segment.get("structure_crop_path"))).resolve())}
    candidates = segment.get("candidate_crop_paths")
    if isinstance(candidates, dict):
        allowed.update(str(Path(str(item)).resolve()) for item in candidates.values() if isinstance(item, str))
    if str(path) not in allowed:
        return None, "SELECTED_CROP_PATH_SEGMENT_MISMATCH"
    return path, None


def _inspect_image(path: Path) -> tuple[str, int, int]:
    try:
        with Image.open(path) as image:
            image.load()
            rgb = image.convert("RGB")
    except Exception as exc:
        raise ValueError("IMAGE_DECODE_FAILED") from exc
    if rgb.width < 2 or rgb.height < 2:
        raise ValueError("IMAGE_EMPTY")
    gray = rgb.convert("L")
    if gray.getextrema()[0] >= 250:
        raise ValueError("IMAGE_BLANK")
    return sha256_file(path), rgb.width, rgb.height


def _prepare_variants(input_path: Path, output_dir: Path, variants: set[str]) -> dict[str, Path]:
    with Image.open(input_path) as source:
        source.load()
        rgb = source.convert("RGB")
    output_dir.mkdir(parents=True, exist_ok=True)
    values: dict[str, Path] = {}
    for variant in sorted(variants):
        if variant == "RGB":
            image = rgb
        elif variant == "GRAY":
            image = rgb.convert("L")
        elif variant == "DENOISE":
            image = rgb.filter(ImageFilter.MedianFilter(size=3))
        else:  # guarded by settings; leave a deterministic failure if configuration is bypassed
            raise ValueError(f"Unknown preprocessing variant: {variant}")
        path = output_dir / f"{variant.lower()}.png"
        image.save(path, format="PNG", optimize=False)
        values[variant] = path.resolve()
    return values


def _load_matching_cache(path: Path, fingerprint: str) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        value = load_json(path)
    except Exception:
        return None
    if not isinstance(value, dict) or value.get("cache_version") != 3 or value.get("fingerprint") != fingerprint:
        return None
    if not isinstance(value.get("candidates"), list):
        return None
    return value


def _aggregate(candidates: list[dict[str, Any]]) -> tuple[str, bool | None, str]:
    successes = [item for item in candidates if item.get("status") == "SUCCESS" and isinstance(item.get("raw_smiles"), str)]
    model_successes = {name for name in _MODEL_ORDER if any(item["model_name"] == name for item in successes)}
    if len(model_successes) == 2:
        raw_values = {str(item["raw_smiles"]) for item in successes}
        match = len(raw_values) == 1
        return "DUAL_CANDIDATES_AVAILABLE", match, "RAW_OUTPUT_IDENTICAL" if match else "RAW_OUTPUT_DIFFERENT"
    if len(model_successes) == 1:
        return "SINGLE_CANDIDATE_AVAILABLE", None, "NOT_COMPARED"
    return "OCSR_FAILED", None, "NOT_COMPARED"


def _model_statuses(candidates: list[dict[str, Any]]) -> list[str]:
    values: list[str] = []
    for model_name, prefix in (("MolScribe", "MOLSCRIBE"), ("DECIMER_IMAGE_TRANSFORMER", "DECIMER")):
        model_candidates = [item for item in candidates if item.get("model_name") == model_name]
        if any(item.get("status") == "SUCCESS" for item in model_candidates):
            values.append(f"{prefix}_SUCCESS")
        elif any(item.get("status") == "TIMEOUT" for item in model_candidates):
            values.extend([f"{prefix}_FAILED", "OCSR_TIMEOUT"])
        else:
            values.append(f"{prefix}_FAILED")
    if not any(item.get("status") == "SUCCESS" for item in candidates):
        values.append("OCSR_FAILED")
    return values


def _reject(base: dict[str, Any], reason: str) -> dict[str, Any]:
    base.update(
        {
            "input_status": "OCSR_INPUT_REJECTED",
            "input_rejection_reason": reason,
            "aggregate_status": "OCSR_INPUT_REJECTED",
            "checkpoint_status": "NOT_APPLICABLE",
        }
    )
    return base


def _issue(segment_id: str, code: str, message: str) -> dict[str, Any]:
    return {"code": code, "message": message[:500], "severity": "WARNING", "details": {"segment_id": segment_id}}


def _safe_component(value: str) -> str:
    return "".join(char if char.isalnum() or char in {"-", "_"} else "_" for char in value)


def json_safe_command(value: object) -> str | None:
    if not isinstance(value, list):
        return None
    return " ".join(str(item) for item in value)
