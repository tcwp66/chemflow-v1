"""Final visual gate for validated, graph-eligible chemical structures.

The stage is intentionally append-only.  It writes a review artifact and a
queue, but never mutates ``resolved_structures.json`` or
``validated_structures.json``.  A downstream Reaction Graph builder must read
this artifact's deterministic ``release_to_graph`` value.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image, UnidentifiedImageError

from chem_workflow.interfaces.base_module import BaseModule, ModuleExecution
from chem_workflow.io import atomic_write_json, load_json, sha256_file, sha256_value
from chem_workflow.modules.visual_reviewer.adapters import (
    DisabledVisualReviewer,
    JsonCommandRdkitStructureRenderer,
    StructureRenderer,
    VisualReviewer,
    VisualReviewerResult,
)
from chem_workflow.schemas.visual_structure_review import (
    REVIEW_STATUS,
    SCHEMA_NAME,
    VISUAL_STRUCTURE_REVIEW_SCHEMA,
)
from chem_workflow.statuses.common import ModuleStatus


VISUAL_REVIEWER_VERSION = "visual-structure-reviewer-1.0.0"
PROMPT_VERSION = "visual-review-v1-blinded"
_MATCH_FIELDS = (
    "scaffold_match",
    "atom_elements_match",
    "substituent_identity_match",
    "substituent_position_match",
    "bond_order_match",
    "charge_match",
    "component_count_match",
    "abbreviation_match",
    "stereo_match",
)
_NON_STEREO_MATCH_FIELDS = tuple(field for field in _MATCH_FIELDS if field != "stereo_match")
_RESOLVED_SYMBOL_STATUSES = {"RESOLVED", "RESOLVED_FROM_TEXT"}


@dataclass(frozen=True)
class VisualStructureReviewSettings:
    validated_structures_path: Path
    resolved_structures_path: Path
    structure_segments_path: Path
    crop_qc_path: Path
    symbol_definitions_path: Path | None = None
    structure_ids: tuple[str, ...] = ()


def _read_data(path: Path) -> dict[str, Any]:
    value = load_json(path)
    if not isinstance(value, dict):
        raise ValueError(f"Expected a JSON object: {path}")
    data = value.get("data", value)
    if not isinstance(data, dict):
        raise ValueError(f"Expected a public data object: {path}")
    return data


def _unique_strings(values: object) -> list[str]:
    if not isinstance(values, list):
        return []
    return list(dict.fromkeys(str(value) for value in values if isinstance(value, str) and value))


def _safe_name(value: str) -> str:
    return "".join(char if char.isalnum() or char in {"-", "_"} else "_" for char in value)


def _asset_path(value: object, source_json: Path) -> Path | None:
    if not isinstance(value, str) or not value.strip():
        return None
    candidate = Path(value)
    if not candidate.is_absolute():
        candidate = source_json.parent / candidate
    return candidate.resolve()


def _inspect_image(path: Path | None) -> tuple[str | None, str | None, str | None]:
    """Return absolute path, hash, and an explicit failure code if any."""
    if path is None:
        return None, None, "ASSET_PATH_MISSING"
    if not path.is_file():
        return str(path), None, "ASSET_NOT_FOUND"
    try:
        with Image.open(path) as image:
            image.verify()
    except (UnidentifiedImageError, OSError, ValueError):
        return str(path), None, "ASSET_IMAGE_INVALID"
    return str(path), sha256_file(path), None


def _neutral_symbol_definition(item: dict[str, Any]) -> dict[str, Any]:
    """Expose definition evidence without exposing a SMILES or arbitration data."""
    provenance = item.get("provenance") if isinstance(item.get("provenance"), list) else []
    return {
        "symbol": item.get("symbol") if isinstance(item.get("symbol"), str) else item.get("normalized_symbol"),
        "role": str(item.get("role") or "UNKNOWN_SYMBOL"),
        "status": str(item.get("status") or "UNRESOLVED"),
        "resolved_value": item.get("resolved_value") if isinstance(item.get("resolved_value"), str) else None,
        "is_molecular_atom": item.get("is_molecular_atom") if isinstance(item.get("is_molecular_atom"), bool) else None,
        "allow_dummy_atom_in_smiles": item.get("allow_dummy_atom_in_smiles") if isinstance(item.get("allow_dummy_atom_in_smiles"), bool) else None,
        "provenance": [
            {
                "source_type": entry.get("source_type"),
                "page": entry.get("page"),
                "bbox": entry.get("bbox"),
                "evidence_text": entry.get("evidence_text"),
            }
            for entry in provenance
            if isinstance(entry, dict)
        ],
    }


def _symbols_require_human_review(definitions: list[dict[str, Any]]) -> bool:
    for item in definitions:
        status = str(item.get("status") or "UNRESOLVED")
        role = str(item.get("role") or "UNKNOWN_SYMBOL")
        if status not in _RESOLVED_SYMBOL_STATUSES or role == "UNKNOWN_SYMBOL":
            return True
        if role == "DUMMY_ATOM":
            return True
    return False


class VisualStructureReviewer(BaseModule):
    """Render selected canonical structures and enforce a blinded visual gate."""

    stage_id = "visual_structure_reviewer"
    schema_name = SCHEMA_NAME
    output_schema = VISUAL_STRUCTURE_REVIEW_SCHEMA

    def __init__(
        self,
        settings: VisualStructureReviewSettings,
        *,
        renderer: StructureRenderer,
        reviewer: VisualReviewer | None = None,
    ) -> None:
        self.settings = settings
        self.renderer = renderer
        self.reviewer = reviewer or DisabledVisualReviewer()

    def empty_data(self) -> dict[str, Any]:
        return {
            "document_id": "unavailable",
            "source_validated_structures_path": "unavailable",
            "source_resolved_structures_path": "unavailable",
            "source_structure_segments_path": "unavailable",
            "source_crop_qc_path": "unavailable",
            "source_symbol_definitions_path": None,
            "reviewer_version": VISUAL_REVIEWER_VERSION,
            "renderer_backend": self.renderer.provenance_config(),
            "reviewer_backend": self.reviewer.provenance_config(),
            "outputs": {
                "visual_structure_review": "unavailable",
                "visual_review_queue": "unavailable",
                "review_bundles_dir": "unavailable",
                "rendered_structures_dir": "unavailable",
            },
            "reviews": [],
            "review_queue": [],
            "status_summary": {"NO_ELIGIBLE_STRUCTURES": 1},
            "document_status": "NO_ELIGIBLE_STRUCTURES",
        }

    def execute(self, context, inputs: dict[str, dict[str, Any]]) -> ModuleExecution:
        del inputs
        paths = {
            "validated": self.settings.validated_structures_path.resolve(),
            "resolved": self.settings.resolved_structures_path.resolve(),
            "segments": self.settings.structure_segments_path.resolve(),
            "crop_qc": self.settings.crop_qc_path.resolve(),
        }
        if self.settings.symbol_definitions_path is not None:
            paths["symbols"] = self.settings.symbol_definitions_path.resolve()
        for name, path in paths.items():
            if not path.is_file():
                raise FileNotFoundError(f"{name} public JSON does not exist: {path}")
        source = {name: _read_data(path) for name, path in paths.items()}
        document_ids = {
            str(data["document_id"])
            for data in source.values()
            if isinstance(data.get("document_id"), str) and data["document_id"]
        }
        if len(document_ids) != 1:
            raise ValueError("Visual-review inputs must share exactly one document_id.")
        document_id = document_ids.pop()
        validated_rows = [
            item
            for item in source["validated"].get("validated_structures", source["validated"].get("structures", []))
            if isinstance(item, dict) and isinstance(item.get("structure_id"), str)
        ]
        if self.settings.structure_ids:
            requested = set(self.settings.structure_ids)
            validated_rows = [item for item in validated_rows if str(item["structure_id"]) in requested]
        resolved_by_id = {
            str(item["structure_id"]): item
            for item in source["resolved"].get("structures", [])
            if isinstance(item, dict) and isinstance(item.get("structure_id"), str)
        }
        segments_by_id = {
            str(item["segment_id"]): item
            for item in source["segments"].get("segments", [])
            if isinstance(item, dict) and isinstance(item.get("segment_id"), str)
        }
        figures_by_id = {
            str(item["figure_id"]): item
            for item in source["segments"].get("figures", [])
            if isinstance(item, dict) and isinstance(item.get("figure_id"), str)
        }
        crops_by_id = {
            str(item["segment_id"]): item
            for item in source["crop_qc"].get("crops", [])
            if isinstance(item, dict) and isinstance(item.get("segment_id"), str)
        }
        symbols_by_segment: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for item in source.get("symbols", {}).get("definitions", []):
            if isinstance(item, dict) and isinstance(item.get("segment_id"), str):
                symbols_by_segment[str(item["segment_id"])].append(item)

        context.prepare()
        artifact_dir = context.artifact_dir / self.stage_id
        renders_dir = artifact_dir / "rendered_structures"
        bundles_dir = artifact_dir / "review_bundles"
        output_paths = {
            "visual_structure_review": artifact_dir / "visual_structure_review.json",
            "visual_review_queue": artifact_dir / "visual_review_queue.json",
            "review_bundles_dir": bundles_dir,
            "rendered_structures_dir": renders_dir,
        }
        reviews: list[dict[str, Any]] = []
        queue: list[dict[str, Any]] = []
        provenance: list[dict[str, Any]] = []
        issues: list[dict[str, Any]] = []
        for validated in sorted(validated_rows, key=lambda item: str(item["structure_id"])):
            if not self._is_in_scope(validated, resolved_by_id.get(str(validated["structure_id"])), segments_by_id.get(str(validated.get("segment_id") or ""))):
                continue
            review, row_provenance, row_issues = self._review_one(
                validated=validated,
                resolved=resolved_by_id.get(str(validated["structure_id"])),
                segment=segments_by_id.get(str(validated.get("segment_id") or "")),
                crop_qc=crops_by_id.get(str(validated.get("segment_id") or "")),
                figure_by_id=figures_by_id,
                definitions=symbols_by_segment.get(str(validated.get("segment_id") or ""), []),
                source_paths=paths,
                renders_dir=renders_dir,
                bundles_dir=bundles_dir,
            )
            reviews.append(review)
            provenance.extend(row_provenance)
            issues.extend(row_issues)
            if not review["release_to_graph"]:
                queue.append(
                    {
                        "structure_id": review["structure_id"],
                        "segment_id": review["segment_id"],
                        "review_status": review["review_status"],
                        "next_action": review["next_action"],
                        "reasons": review["unexplained_differences"] or [review["review_status"]],
                        "evidence_refs": review["evidence_refs"],
                    }
                )
        summary = Counter(review["review_status"] for review in reviews)
        summary["RELEASE_TO_GRAPH"] = sum(item["release_to_graph"] for item in reviews)
        if not reviews:
            document_status, module_status = "NO_ELIGIBLE_STRUCTURES", ModuleStatus.NO_DATA
        elif any(item["review_status"] == "RDKIT_RENDER_FAILED" for item in reviews):
            document_status, module_status = "RDKIT_RENDER_UNAVAILABLE", ModuleStatus.REVIEW_REQUIRED
        elif queue:
            document_status, module_status = "REVIEW_REQUIRED", ModuleStatus.REVIEW_REQUIRED
        else:
            document_status, module_status = "VISUAL_REVIEW_COMPLETE", ModuleStatus.SUCCESS
        bare = {"document_id": document_id, "reviewer_version": VISUAL_REVIEWER_VERSION}
        atomic_write_json(output_paths["visual_structure_review"], {**bare, "reviews": reviews, "status_summary": dict(sorted(summary.items()))})
        atomic_write_json(output_paths["visual_review_queue"], {**bare, "queue": queue})
        data = {
            "document_id": document_id,
            "source_validated_structures_path": str(paths["validated"]),
            "source_resolved_structures_path": str(paths["resolved"]),
            "source_structure_segments_path": str(paths["segments"]),
            "source_crop_qc_path": str(paths["crop_qc"]),
            "source_symbol_definitions_path": str(paths["symbols"]) if "symbols" in paths else None,
            "reviewer_version": VISUAL_REVIEWER_VERSION,
            "renderer_backend": self.renderer.provenance_config(),
            "reviewer_backend": self.reviewer.provenance_config(),
            "outputs": {key: str(path.resolve()) for key, path in output_paths.items()},
            "reviews": reviews,
            "review_queue": queue,
            "status_summary": dict(sorted(summary.items())),
            "document_status": document_status,
        }
        return ModuleExecution(
            status=module_status,
            data=data,
            provenance=provenance,
            issues=issues,
            metrics={"candidate_count": len(reviews), "release_to_graph_count": sum(item["release_to_graph"] for item in reviews), "review_queue_count": len(queue)},
        )

    @staticmethod
    def _is_in_scope(validated: dict[str, Any], resolved: dict[str, Any] | None, segment: dict[str, Any] | None) -> bool:
        del resolved, segment
        if validated.get("release_to_graph") is not True or validated.get("release_connectivity") is not True:
            return False
        if not isinstance(validated.get("canonical_smiles_isomeric"), str):
            return False
        # The known roles make the intended scope explicit.  A released
        # ``unknown`` is also reviewed rather than silently omitted: it may be
        # a ligand/catalyst whose role has not yet been represented by the
        # upstream public schema.  Extra review is safe; omitted evidence is
        # not.  Reagents without a structure segment subsequently receive the
        # explicit REVIEW_BUNDLE_INVALID status and cannot enter the graph.
        return True

    def _review_one(
        self,
        *,
        validated: dict[str, Any],
        resolved: dict[str, Any] | None,
        segment: dict[str, Any] | None,
        crop_qc: dict[str, Any] | None,
        figure_by_id: dict[str, dict[str, Any]],
        definitions: list[dict[str, Any]],
        source_paths: dict[str, Path],
        renders_dir: Path,
        bundles_dir: Path,
    ) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
        structure_id = str(validated["structure_id"])
        segment_id = str(validated.get("segment_id") or structure_id)
        role = self._role(validated, resolved, segment)
        figure_id = segment.get("figure_id") if isinstance(segment, dict) and isinstance(segment.get("figure_id"), str) else None
        figure = figure_by_id.get(figure_id or "")
        figure_path = _asset_path(figure.get("image_path") if isinstance(figure, dict) else None, source_paths["segments"])
        structure_path = _asset_path(
            crop_qc.get("selected_crop_path") if isinstance(crop_qc, dict) else (segment.get("structure_crop_path") if isinstance(segment, dict) else None),
            source_paths["crop_qc"] if isinstance(crop_qc, dict) else source_paths["segments"],
        )
        context_path = _asset_path(segment.get("context_crop_path") if isinstance(segment, dict) else None, source_paths["segments"])
        original_crop_path, figure_hash, figure_error = _inspect_image(figure_path)
        structure_crop_path, structure_hash, structure_error = _inspect_image(structure_path)
        context_crop_path, context_hash, context_error = _inspect_image(context_path)
        evidence_refs = _unique_strings(validated.get("evidence_refs")) or [f"visual-review:{structure_id}"]
        provenance: list[dict[str, Any]] = []
        for kind, path, digest, error in (
            ("ORIGINAL_FIGURE", original_crop_path, figure_hash, figure_error),
            ("STRUCTURE_CROP", structure_crop_path, structure_hash, structure_error),
            ("CONTEXT_CROP", context_crop_path, context_hash, context_error),
        ):
            if path and digest:
                provenance.append(
                    {
                        "evidence_id": f"visual-{kind.lower()}-{sha256_value([structure_id, digest])[:16]}",
                        "producer": self.stage_id,
                        "source_type": kind,
                        "source_ref": path,
                        "source_hash": digest,
                        "page": segment.get("page_number") if isinstance(segment, dict) and isinstance(segment.get("page_number"), int) else None,
                        "bbox": segment.get("bbox_figure") if isinstance(segment, dict) and isinstance(segment.get("bbox_figure"), list) else None,
                        "field_paths": ["reviews"],
                        "notes": None,
                    }
                )
        asset_errors = [error for error in (figure_error, structure_error, context_error) if error]
        base = self._base_record(
            structure_id=structure_id,
            segment_id=segment_id,
            figure_id=figure_id,
            label=validated.get("compound_label"),
            role=role,
            original_crop_path=original_crop_path,
            structure_crop_path=structure_crop_path,
            context_crop_path=context_crop_path,
            validated=validated,
            evidence_refs=evidence_refs,
        )
        if asset_errors:
            base.update(
                {
                    "review_status": "REVIEW_BUNDLE_INVALID",
                    "unexplained_differences": asset_errors,
                    "next_action": "HUMAN_REVIEW_REQUIRED",
                }
            )
            return base, provenance, [self._issue("REVIEW_BUNDLE_INVALID", "Required visual evidence asset is unavailable or undecodable.", structure_id, errors=asset_errors)]
        render = self.renderer.render(str(validated["canonical_smiles_isomeric"]))
        if render.status != "SUCCESS" or render.png_bytes is None:
            base.update(
                {
                    "review_status": "RDKIT_RENDER_FAILED",
                    "unexplained_differences": [str(render.error_code or "RDKIT_RENDER_FAILED")],
                    "next_action": "HUMAN_REVIEW_REQUIRED",
                }
            )
            return base, provenance, [self._issue(str(render.error_code or "RDKIT_RENDER_FAILED"), str(render.error_message or "RDKit structure rendering failed."), structure_id)]
        rendered_path = (renders_dir / f"{_safe_name(structure_id)}.png").resolve()
        rendered_path.parent.mkdir(parents=True, exist_ok=True)
        rendered_path.write_bytes(render.png_bytes)
        rendered_path_string, rendered_hash, rendered_error = _inspect_image(rendered_path)
        if rendered_error:
            base.update(
                {
                    "review_status": "RDKIT_RENDER_FAILED",
                    "unexplained_differences": [rendered_error],
                    "next_action": "HUMAN_REVIEW_REQUIRED",
                }
            )
            return base, provenance, [self._issue(rendered_error, "RDKit renderer did not create a readable evidence image.", structure_id)]
        base["rendered_structure_path"] = rendered_path_string
        provenance.append(
            {
                "evidence_id": f"visual-rdkit-render-{sha256_value([structure_id, rendered_hash])[:16]}",
                "producer": self.stage_id,
                "source_type": "RDKIT_2D_RENDER",
                "source_ref": rendered_path_string or str(rendered_path),
                "source_hash": rendered_hash,
                "page": None,
                "bbox": None,
                "field_paths": ["reviews.rendered_structure_path"],
                "notes": f"RDKit version: {render.rdkit_version or 'unknown'}",
            }
        )
        bundle = self._blind_bundle(
            base=base,
            validated=validated,
            definitions=definitions,
            asset_hashes={"original_figure": figure_hash, "structure_crop": structure_hash, "context_crop": context_hash, "rdkit_render": rendered_hash},
        )
        bundle_path = (bundles_dir / f"{_safe_name(structure_id)}.json").resolve()
        atomic_write_json(bundle_path, bundle)
        base["review_bundle_path"] = str(bundle_path)
        provenance.append(
            {
                "evidence_id": f"visual-bundle-{sha256_value(bundle)[:16]}",
                "producer": self.stage_id,
                "source_type": "BLINDED_VISUAL_REVIEW_BUNDLE",
                "source_ref": str(bundle_path),
                "source_hash": sha256_file(bundle_path),
                "page": None,
                "bbox": None,
                "field_paths": ["reviews.review_bundle_path"],
                "notes": "OCSR model origin and initial arbitration reasoning intentionally omitted.",
            }
        )
        if _symbols_require_human_review(definitions):
            base.update(
                {
                    "review_status": "HUMAN_REVIEW_REQUIRED",
                    "unexplained_differences": ["SYMBOL_DEFINITION_UNRESOLVED_OR_CONFLICT"],
                    "next_action": "HUMAN_REVIEW_REQUIRED",
                }
            )
            return base, provenance, [self._issue("SYMBOL_DEFINITION_UNRESOLVED_OR_CONFLICT", "Symbol evidence prohibits formal visual release.", structure_id)]
        reviewer_result = self.reviewer.review(bundle)
        self._apply_reviewer_result(base, reviewer_result)
        self._apply_release_rule(base, validated)
        local_issues: list[dict[str, Any]] = []
        if not base["release_to_graph"]:
            local_issues.append(self._issue(base["review_status"], "Visual review did not satisfy the deterministic Reaction Graph release rule.", structure_id, next_action=base["next_action"]))
        return base, provenance, local_issues

    @staticmethod
    def _role(validated: dict[str, Any], resolved: dict[str, Any] | None, segment: dict[str, Any] | None) -> str:
        for item in (resolved, segment, validated):
            if isinstance(item, dict):
                for key in ("reaction_role", "participant_role", "source_reaction_role"):
                    value = item.get(key)
                    if isinstance(value, str) and value:
                        return value.casefold()
        return "unknown"

    @staticmethod
    def _base_record(
        *,
        structure_id: str,
        segment_id: str,
        figure_id: str | None,
        label: object,
        role: str,
        original_crop_path: str | None,
        structure_crop_path: str | None,
        context_crop_path: str | None,
        validated: dict[str, Any],
        evidence_refs: list[str],
    ) -> dict[str, Any]:
        return {
            "structure_id": structure_id,
            "segment_id": segment_id,
            "figure_id": figure_id,
            "compound_label": label if isinstance(label, str) else None,
            "reaction_role": role,
            "original_crop_path": original_crop_path,
            "structure_crop_path": structure_crop_path,
            "context_crop_path": context_crop_path,
            "rendered_structure_path": None,
            "review_bundle_path": None,
            "scaffold_match": None,
            "atom_elements_match": None,
            "substituent_identity_match": None,
            "substituent_position_match": None,
            "bond_order_match": None,
            "charge_match": None,
            "component_count_match": None,
            "abbreviation_match": None,
            "stereo_match": None,
            "missing_in_render": [],
            "extra_in_render": [],
            "unexplained_differences": [],
            "review_status": "HUMAN_REVIEW_REQUIRED",
            "confidence": None,
            "evidence_refs": evidence_refs,
            "reviewer_model": None,
            "prompt_version": PROMPT_VERSION,
            "rdkit_connectivity_status": "RDKIT_CONNECTIVITY_PASS" if validated.get("release_connectivity") is True else "RDKIT_CONNECTIVITY_FAIL",
            "rdkit_stereo_status": "RDKIT_STEREO_PASS" if validated.get("release_stereo") is True else "RDKIT_STEREO_NOT_CONFIRMED",
            "visual_stereo_pass": False,
            "release_to_graph": False,
            "next_action": "HUMAN_REVIEW_REQUIRED",
        }

    @staticmethod
    def _blind_bundle(*, base: dict[str, Any], validated: dict[str, Any], definitions: list[dict[str, Any]], asset_hashes: dict[str, str | None]) -> dict[str, Any]:
        """The only payload seen by the independent reviewer.

        Intentionally omitted: raw/selected SMILES, candidate IDs, OCSR model
        names, comparison status, selection source, and decision reasons.
        """
        return {
            "bundle_schema": "chem_workflow.visual_review_bundle",
            "bundle_version": PROMPT_VERSION,
            "review_id": f"visual:{base['structure_id']}",
            "structure_id": base["structure_id"],
            "structure_context": {
                "compound_label": base["compound_label"],
                "reaction_role": base["reaction_role"],
                "figure_id": base["figure_id"],
            },
            "images": [
                {"role": "original_figure", "path": base["original_crop_path"], "sha256": asset_hashes.get("original_figure")},
                {"role": "context_crop", "path": base["context_crop_path"], "sha256": asset_hashes.get("context_crop")},
                {"role": "structure_crop", "path": base["structure_crop_path"], "sha256": asset_hashes.get("structure_crop")},
                {"role": "rdkit_render", "path": base["rendered_structure_path"], "sha256": asset_hashes.get("rdkit_render")},
            ],
            "symbol_definitions": [_neutral_symbol_definition(item) for item in definitions],
            "validation_summary": {
                "formal_charge": validated.get("formal_charge"),
                "fragment_count": validated.get("fragment_count"),
                "component_type": validated.get("component_type"),
                "stereo_present": str(validated.get("stereo_status") or "") != "STEREO_NOT_APPLICABLE",
                "render_source": "RDKit canonical 2D rendering",
            },
            "arbitration_summary": {
                "selection_eligible": True,
                "selection_reasoning_visible": False,
                "ocrs_model_origin_visible": False,
            },
            "required_checks": list(_MATCH_FIELDS),
            "review_output_contract": {
                "allowed_outcomes": ["PASS", "FAIL", "INSUFFICIENT_EVIDENCE"],
                "forbidden": ["SMILES", "candidate selection", "release decision", "structure modification"],
            },
        }

    def _apply_reviewer_result(self, base: dict[str, Any], result: VisualReviewerResult) -> None:
        status_map = {
            "NOT_CONFIGURED": "REVIEWER_NOT_CONFIGURED",
            "TIMEOUT": "REVIEWER_TIMEOUT",
            "FAILED": "REVIEWER_FAILED",
            "INVALID": "REVIEWER_INVALID_OUTPUT",
            "SCOPE_VIOLATION": "REVIEWER_SCOPE_VIOLATION",
        }
        if result.status != "SUCCESS" or not isinstance(result.review, dict):
            base.update(
                {
                    "review_status": status_map.get(result.status, "REVIEWER_INVALID_OUTPUT"),
                    "unexplained_differences": [str(result.error_code or "VISUAL_REVIEW_NOT_AVAILABLE")],
                    "next_action": "HUMAN_REVIEW_REQUIRED",
                }
            )
            return
        review = result.review
        outcome = review.get("outcome")
        if outcome not in {"PASS", "FAIL", "INSUFFICIENT_EVIDENCE"}:
            base.update({"review_status": "REVIEWER_INVALID_OUTPUT", "unexplained_differences": ["REVIEWER_OUTCOME_INVALID"], "next_action": "HUMAN_REVIEW_REQUIRED"})
            return
        for field in _MATCH_FIELDS:
            value = review.get(field)
            if not isinstance(value, bool) and value is not None:
                base.update({"review_status": "REVIEWER_INVALID_OUTPUT", "unexplained_differences": [f"REVIEWER_{field.upper()}_INVALID"], "next_action": "HUMAN_REVIEW_REQUIRED"})
                return
            base[field] = value
        for field in ("missing_in_render", "extra_in_render", "unexplained_differences"):
            values = review.get(field, [])
            if not isinstance(values, list) or not all(isinstance(value, str) for value in values):
                base.update({"review_status": "REVIEWER_INVALID_OUTPUT", "unexplained_differences": [f"REVIEWER_{field.upper()}_INVALID"], "next_action": "HUMAN_REVIEW_REQUIRED"})
                return
            base[field] = values
        confidence = review.get("confidence")
        if confidence is not None and (not isinstance(confidence, (int, float)) or isinstance(confidence, bool) or not 0 <= confidence <= 1):
            base.update({"review_status": "REVIEWER_INVALID_OUTPUT", "unexplained_differences": ["REVIEWER_CONFIDENCE_INVALID"], "next_action": "HUMAN_REVIEW_REQUIRED"})
            return
        base["confidence"] = float(confidence) if isinstance(confidence, (int, float)) and not isinstance(confidence, bool) else None
        base["reviewer_model"] = review.get("reviewer_model") if isinstance(review.get("reviewer_model"), str) else None
        base["prompt_version"] = review.get("prompt_version") if isinstance(review.get("prompt_version"), str) else PROMPT_VERSION
        if any(base[field] is None for field in _NON_STEREO_MATCH_FIELDS):
            base.update({"review_status": "HUMAN_REVIEW_REQUIRED", "unexplained_differences": [*base["unexplained_differences"], "VISUAL_CHECK_INCOMPLETE"], "next_action": "HUMAN_REVIEW_REQUIRED"})
            return
        if outcome == "INSUFFICIENT_EVIDENCE":
            base.update({"review_status": "HUMAN_REVIEW_REQUIRED", "next_action": "HUMAN_REVIEW_REQUIRED"})
            return
        has_difference = (
            outcome == "FAIL"
            or any(base[field] is False for field in _MATCH_FIELDS)
            or bool(base["missing_in_render"])
            or bool(base["extra_in_render"])
            or bool(base["unexplained_differences"])
        )
        if has_difference:
            base.update({"review_status": "VISUAL_REVIEW_FAIL", "next_action": "RETURN_TO_STRUCTURE_ARBITRATION"})
        else:
            base.update({"review_status": "VISUAL_REVIEW_PASS", "next_action": "ALLOW_REACTION_GRAPH"})

    @staticmethod
    def _apply_release_rule(base: dict[str, Any], validated: dict[str, Any]) -> None:
        stereo_required = str(validated.get("stereo_status") or "") != "STEREO_NOT_APPLICABLE"
        base["visual_stereo_pass"] = base["stereo_match"] is True if stereo_required else True
        passes = base["review_status"] == "VISUAL_REVIEW_PASS" and base["rdkit_connectivity_status"] == "RDKIT_CONNECTIVITY_PASS"
        if stereo_required:
            passes = passes and base["visual_stereo_pass"] and base["rdkit_stereo_status"] == "RDKIT_STEREO_PASS"
        base["release_to_graph"] = bool(passes)
        if not passes and base["review_status"] == "VISUAL_REVIEW_PASS":
            base["review_status"] = "HUMAN_REVIEW_REQUIRED"
            base["unexplained_differences"] = [*base["unexplained_differences"], "RDKIT_OR_VISUAL_STEREO_GATE_NOT_SATISFIED"]
            base["next_action"] = "HUMAN_REVIEW_REQUIRED"

    @staticmethod
    def _issue(code: str, message: str, structure_id: str, **details: object) -> dict[str, Any]:
        return {"code": code, "message": message, "severity": "WARNING", "details": {"structure_id": structure_id, **details}}
