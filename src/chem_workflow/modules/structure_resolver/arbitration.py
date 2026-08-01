"""Evidence-bound candidate arbitration; AI is supplemental and non-releasing."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path
import re
from typing import Any

from jsonschema import Draft202012Validator

from chem_workflow.interfaces.base_module import ModuleExecution
from chem_workflow.io import atomic_write_json, load_json, sha256_file, sha256_value
from chem_workflow.modules.structure_resolver.ai_proposal_exchange import portable_proposal_request
from chem_workflow.modules.structure_resolver.contract import StructureResolverModule
from chem_workflow.modules.structure_resolver.rdkit_adapter import DisabledRdkitComparator, RdkitCandidateComparator
from chem_workflow.modules.structure_resolver.review import (
    AiReviewProvider,
    BackrenderReviewProvider,
    DisabledAiReviewProvider,
    DisabledBackrenderReviewProvider,
    make_side_by_side_review,
    save_backrender,
)
from chem_workflow.schemas.structure_arbitration import AI_REVIEW_RECORD_SCHEMA, BACKRENDER_REVIEW_RECORD_SCHEMA, REVIEW_QUEUE_ITEM_SCHEMA, STRUCTURE_ARBITRATION_SCHEMA
from chem_workflow.statuses.common import ModuleStatus

ARBITRATION_VERSION = "candidate-arbitration-1.7.0"
_VARIANT_RANK = {"RGB": 0, "GRAY": 1, "DENOISE": 2}


@dataclass(frozen=True)
class ArbitrationSettings:
    crop_qc_path: Path
    structure_segments_path: Path
    ocsr_candidates_path: Path
    # Topology and mapping can enrich review context but are never a
    # prerequisite for structure identity arbitration.
    reaction_topology_path: Path | None = None
    multimodal_mapping_path: Path | None = None
    reaction_scene_path: Path | None = None
    symbol_definitions_path: Path | None = None
    symbol_observations_path: Path | None = None
    ai_vision_proposals_path: Path | None = None
    ai_vision_receipt_paths: tuple[Path, ...] = ()
    ai_vision_abbreviation_registry_path: Path | None = None
    allow_ai_vision_candidate_recovery: bool = False
    # An explicit, user-authorized recovery mode for a closed instance crop
    # whose primary MolScribe candidate parses but is visually rejected.  It
    # remains a source-hash-bound proposal and cannot release a structure.
    allow_ai_vision_repair_after_visual_mismatch: bool = False
    # When an external Codex decision file is supplied, let it audit an
    # already archived single MolScribe candidate.  This is deliberately
    # distinct from AI candidate recovery: only select/reject actions are
    # accepted and no molecular graph can be proposed or changed.
    audit_existing_ocsr_candidates: bool = False
    segment_ids: tuple[str, ...] = ()
    render_review_images: bool = True


class StructureCandidateArbitrator(StructureResolverModule):
    """Fixed deterministic resolver stage plus an external, bounded AI hook."""

    stage_id = "structure_arbitration"
    producer_module = "structure_resolver"
    schema_name = "chem_workflow.structure_arbitration"
    output_schema = STRUCTURE_ARBITRATION_SCHEMA

    def __init__(
        self,
        settings: ArbitrationSettings,
        *,
        rdkit_comparator: RdkitCandidateComparator | None = None,
        ai_reviewer: AiReviewProvider | None = None,
        backrender_reviewer: BackrenderReviewProvider | None = None,
    ) -> None:
        self.settings = settings
        self.rdkit_comparator = rdkit_comparator or DisabledRdkitComparator()
        self.ai_reviewer = ai_reviewer or DisabledAiReviewProvider()
        self.backrender_reviewer = backrender_reviewer or DisabledBackrenderReviewProvider()

    def empty_data(self) -> dict:
        return {
            "document_id": "unavailable",
            "source_crop_qc_path": None,
            "source_segments_path": None,
            "source_ocsr_candidates_path": None,
            "source_topology_path": None,
            "source_mapping_path": None,
            "source_reaction_scene_path": None,
            "source_symbol_definitions_path": None,
            "source_symbol_observations_path": None,
            "source_ai_vision_proposals_path": None,
            "source_ai_vision_proposals_sha256": None,
            "source_ai_vision_receipt_paths": [],
            "source_ai_vision_receipt_sha256": [],
            "source_ai_vision_abbreviation_registry_path": None,
            "source_ai_vision_abbreviation_registry_sha256": None,
            "outputs": {
                "structure_arbitration": "unavailable",
                "ai_structure_review": "unavailable",
                "ai_vision_proposal_requests": "unavailable",
                "backrender_review": "unavailable",
                "resolved_structures": "unavailable",
                "review_queue": "unavailable",
            },
            "rdkit_backend": {},
            "resolved_structures": [],
            "status_summary": {},
            "document_status": "NO_STRUCTURES",
        }

    def execute(self, context, inputs: dict[str, dict[str, Any]]) -> ModuleExecution:
        del inputs
        paths = {name: path.resolve() for name, path in {
            "crop_qc": self.settings.crop_qc_path,
            "segments": self.settings.structure_segments_path,
            "ocsr": self.settings.ocsr_candidates_path,
            "topology": self.settings.reaction_topology_path,
            "mapping": self.settings.multimodal_mapping_path,
            "scene": self.settings.reaction_scene_path,
        }.items() if path is not None}
        if self.settings.symbol_definitions_path is not None:
            paths["symbol_definitions"] = self.settings.symbol_definitions_path.resolve()
        if self.settings.symbol_observations_path is not None:
            paths["symbol_observations"] = self.settings.symbol_observations_path.resolve()
        proposal_path = self.settings.ai_vision_proposals_path.resolve() if self.settings.ai_vision_proposals_path is not None else None
        if proposal_path is not None and not proposal_path.is_file():
            raise ValueError("Configured AI vision proposal file does not exist.")
        receipt_paths = tuple(path.resolve() for path in self.settings.ai_vision_receipt_paths)
        if any(not path.is_file() for path in receipt_paths):
            raise ValueError("Configured AI vision proposal receipt does not exist.")
        abbreviation_registry_path = self.settings.ai_vision_abbreviation_registry_path.resolve() if self.settings.ai_vision_abbreviation_registry_path is not None else None
        if abbreviation_registry_path is not None and not abbreviation_registry_path.is_file():
            raise ValueError("Configured AI vision abbreviation registry does not exist.")
        abbreviation_registry = _load_ai_vision_abbreviation_registry(abbreviation_registry_path)
        data = {name: _read_public_data(path) for name, path in paths.items()}
        document_id = _common_document_id(data)
        segments = {str(item["segment_id"]): item for item in data["segments"].get("segments", []) if isinstance(item, dict) and isinstance(item.get("segment_id"), str)}
        crops = {str(item["segment_id"]): item for item in data["crop_qc"].get("crops", []) if isinstance(item, dict) and isinstance(item.get("segment_id"), str)}
        targets = {str(item["segment_id"]): item for item in data["ocsr"].get("targets", []) if isinstance(item, dict) and isinstance(item.get("segment_id"), str)}
        figures = {str(item["figure_id"]): item for item in data.get("topology", {}).get("figures", []) if isinstance(item, dict) and isinstance(item.get("figure_id"), str)}
        mapping_by_object = {str(item["figure_object_id"]): item for item in data.get("mapping", {}).get("mappings", []) if isinstance(item, dict) and isinstance(item.get("figure_object_id"), str)}
        scene_by_figure = {str(item["figure_id"]): item for item in data.get("scene", {}).get("figures", []) if isinstance(item, dict) and isinstance(item.get("figure_id"), str)}
        symbols_by_segment: dict[str, list[dict[str, Any]]] = {}
        for item in data.get("symbol_definitions", {}).get("definitions", []):
            if isinstance(item, dict) and isinstance(item.get("segment_id"), str):
                symbols_by_segment.setdefault(str(item["segment_id"]), []).append(item)
        observations_by_segment: dict[str, list[dict[str, Any]]] = {}
        for item in data.get("symbol_observations", {}).get("observations", []):
            if isinstance(item, dict) and isinstance(item.get("segment_id"), str):
                observations_by_segment.setdefault(str(item["segment_id"]), []).append(item)
        selected_ids = sorted(set(crops) | set(targets))
        if self.settings.segment_ids:
            selected_ids = [item for item in selected_ids if item in set(self.settings.segment_ids)]

        context.prepare()
        artifact_dir = context.artifact_dir / "structure_arbitration"
        backrender_dir = artifact_dir / "backrenders"
        review_image_dir = artifact_dir / "review_images"
        output_paths = {
            "structure_arbitration": artifact_dir / "structure_arbitration.json",
            "ai_structure_review": artifact_dir / "ai_structure_review.json",
            "ai_vision_proposal_requests": artifact_dir / "ai_vision_proposal_requests.json",
            "backrender_review": artifact_dir / "backrender_review.json",
            "resolved_structures": artifact_dir / "resolved_structures.json",
            "review_queue": artifact_dir / "review_queue.json",
        }
        records: list[dict[str, Any]] = []
        comparisons: list[dict[str, Any]] = []
        ai_reviews: list[dict[str, Any]] = []
        backrender_reviews: list[dict[str, Any]] = []
        review_queue: list[dict[str, Any]] = []
        ai_vision_proposal_requests: list[dict[str, Any]] = []
        provenance: list[dict[str, Any]] = []
        issues: list[dict[str, Any]] = []

        for segment_id in selected_ids:
            crop = crops.get(segment_id)
            segment = segments.get(segment_id)
            target = targets.get(segment_id)
            structure_id = f"structure:{segment_id}"
            record, comparison, ai_review, backrender_review, queue_entry, evidence, local_issues = self._arbitrate_one(
                structure_id=structure_id,
                segment_id=segment_id,
                crop=crop,
                segment=segment,
                target=target,
                figure=figures.get(str(segment.get("figure_id")) if isinstance(segment, dict) else ""),
                mapping=mapping_by_object.get(str(segment.get("figure_object_id")) if isinstance(segment, dict) and segment.get("figure_object_id") else ""),
                scene=scene_by_figure.get(str(segment.get("figure_id")) if isinstance(segment, dict) else ""),
                symbol_definitions=symbols_by_segment.get(segment_id, []),
                symbol_observations=observations_by_segment.get(segment_id, []),
                abbreviation_registry=abbreviation_registry,
                backrender_dir=backrender_dir,
                review_image_dir=review_image_dir,
            )
            records.append(record)
            comparisons.append(comparison)
            ai_reviews.append(ai_review)
            backrender_reviews.append(backrender_review)
            if queue_entry is not None:
                review_queue.append(queue_entry)
                package = queue_entry.get("review_package")
                if isinstance(package, dict) and package.get("proposal_contract") == "chem_workflow.ai_vision_structure_proposal":
                    ai_vision_proposal_requests.append(portable_proposal_request(package))
            provenance.extend(evidence)
            issues.extend(local_issues)

        summary = Counter(record["comparison_status"] for record in records)
        summary.update(record["ai_review_status"] for record in records if record["ai_review_status"] != "NOT_REQUESTED")
        summary.update(record["backrender_review_status"] for record in records if record["backrender_review_status"] != "NOT_REQUESTED")
        if not records:
            document_status, module_status = "NO_STRUCTURES", ModuleStatus.NO_DATA
        elif any(record["comparison_status"] == "RDKIT_UNAVAILABLE" for record in records):
            document_status, module_status = "RDKIT_UNAVAILABLE", ModuleStatus.REVIEW_REQUIRED
        elif review_queue:
            document_status, module_status = "REVIEW_REQUIRED", ModuleStatus.REVIEW_REQUIRED
        else:
            document_status, module_status = "ARBITRATION_COMPLETE", ModuleStatus.SUCCESS
        _validate_rows(ai_reviews, AI_REVIEW_RECORD_SCHEMA, "ai_structure_review")
        _validate_rows(backrender_reviews, BACKRENDER_REVIEW_RECORD_SCHEMA, "backrender_review")
        _validate_rows(review_queue, REVIEW_QUEUE_ITEM_SCHEMA, "review_queue")
        bare_common = {"document_id": document_id, "arbitration_version": ARBITRATION_VERSION}
        atomic_write_json(output_paths["structure_arbitration"], {**bare_common, "comparisons": comparisons, "status_summary": dict(sorted(summary.items()))})
        atomic_write_json(output_paths["ai_structure_review"], {**bare_common, "reviews": ai_reviews})
        atomic_write_json(output_paths["ai_vision_proposal_requests"], {**bare_common, "requests": ai_vision_proposal_requests})
        atomic_write_json(output_paths["backrender_review"], {**bare_common, "reviews": backrender_reviews})
        atomic_write_json(output_paths["resolved_structures"], {**bare_common, "structures": records, "status_summary": dict(sorted(summary.items()))})
        atomic_write_json(output_paths["review_queue"], {**bare_common, "queue": review_queue})
        output_strings = {name: str(path.resolve()) for name, path in output_paths.items()}
        artifact_data = {
            "document_id": document_id,
            "source_crop_qc_path": str(paths["crop_qc"]),
            "source_segments_path": str(paths["segments"]),
            "source_ocsr_candidates_path": str(paths["ocsr"]),
            "source_topology_path": str(paths["topology"]) if "topology" in paths else None,
            "source_mapping_path": str(paths["mapping"]) if "mapping" in paths else None,
            "source_reaction_scene_path": str(paths["scene"]) if "scene" in paths else None,
            "source_symbol_definitions_path": str(paths["symbol_definitions"]) if "symbol_definitions" in paths else None,
            "source_symbol_observations_path": str(paths["symbol_observations"]) if "symbol_observations" in paths else None,
            "source_ai_vision_proposals_path": str(proposal_path) if proposal_path else None,
            "source_ai_vision_proposals_sha256": sha256_file(proposal_path) if proposal_path else None,
            "source_ai_vision_receipt_paths": [str(path) for path in receipt_paths],
            "source_ai_vision_receipt_sha256": [sha256_file(path) for path in receipt_paths],
            "source_ai_vision_abbreviation_registry_path": str(abbreviation_registry_path) if abbreviation_registry_path else None,
            "source_ai_vision_abbreviation_registry_sha256": sha256_file(abbreviation_registry_path) if abbreviation_registry_path else None,
            "outputs": output_strings,
            "rdkit_backend": self.rdkit_comparator.provenance_config(),
            "resolved_structures": records,
            "status_summary": dict(sorted(summary.items())),
            "document_status": document_status,
        }
        return ModuleExecution(
            status=module_status,
            data=artifact_data,
            provenance=provenance,
            issues=issues,
            metrics={
                "structure_count": len(records),
                "automatic_pass_count": sum(item["release_to_final"] for item in records),
                "review_queue_count": len(review_queue),
                "ai_selected_count": sum(item["selection_source"] == "AI_SELECTED" for item in records),
                "ai_proposed_count": sum(item["selection_source"] == "AI_PROPOSED" for item in records),
                "backrender_failure_count": sum(item["backrender_review_status"] == "BACKRENDER_REVIEW_FAILED" for item in records),
            },
        )

    def _arbitrate_one(self, *, structure_id: str, segment_id: str, crop: dict[str, Any] | None, segment: dict[str, Any] | None, target: dict[str, Any] | None, figure: dict[str, Any] | None, mapping: dict[str, Any] | None, scene: dict[str, Any] | None, symbol_definitions: list[dict[str, Any]], symbol_observations: list[dict[str, Any]], abbreviation_registry: dict[str, Any] | None, backrender_dir: Path, review_image_dir: Path) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any] | None, list[dict[str, Any]], list[dict[str, Any]]]:
        base = _resolved_base(structure_id, segment_id, segment, crop, target)
        evidence_ids = list(base["evidence_refs"])
        symbol_evidence_ids = _symbol_evidence_refs(symbol_definitions)
        visual_evidence_ids = [str(item["observation_id"]) for item in symbol_observations if isinstance(item.get("observation_id"), str)]
        base["evidence_refs"] = list(dict.fromkeys([*base["evidence_refs"], *symbol_evidence_ids, *visual_evidence_ids]))
        if isinstance(scene, dict):
            base["evidence_refs"] = list(dict.fromkeys([*base["evidence_refs"], *[str(value) for value in scene.get("evidence_refs", []) if isinstance(value, str)]]))
        evidence_ids = list(base["evidence_refs"])
        crop_released = isinstance(crop, dict) and crop.get("release_to_ocsr") is True and crop.get("status") == "CROP_PASS"
        selected = _pick_two_candidates(target)
        candidate_a, candidate_b = _randomize_candidate_labels(structure_id, selected)
        base["candidate_a_id"] = candidate_a.get("candidate_id") if candidate_a else None
        base["candidate_b_id"] = candidate_b.get("candidate_id") if candidate_b else None
        source_crop = _source_crop(crop, segment)
        figure_path = _path_or_none(figure.get("image_path") if isinstance(figure, dict) else None)
        context_path = _path_or_none(segment.get("context_crop_path") if isinstance(segment, dict) else None)
        if not crop_released:
            reason = str(crop.get("status") if isinstance(crop, dict) else "CROP_QC_RECORD_MISSING")
            base.update({"comparison_status": "CROP_GATE_REVIEW", "stereo_status": "NOT_EVALUATED", "decision_reasons": ["CROP_GATE_NOT_PASSED", reason]})
            package = _review_package(structure_id, segment_id, candidate_a, candidate_b, source_crop, context_path, figure_path, crop, segment, mapping, symbol_definitions, None, None)
            ai_record, back_record, queue = _human_queue_without_ai(base, package, "CROP_GATE_REVIEW")
            return base, {"structure_id": structure_id, "comparison_status": "CROP_GATE_REVIEW", "candidate_ids": [base["candidate_a_id"], base["candidate_b_id"]], "rdkit": None}, ai_record, back_record, queue, _provenance(structure_id, segment, evidence_ids, "Crop gate failed; no OCSR result was promoted or bypassed."), []
        if not selected:
            recovered = self._recover_ai_vision_candidate(
                base=base,
                segment=segment,
                crop=crop,
                source_crop=source_crop,
                context_path=context_path,
                figure_path=figure_path,
                mapping=mapping,
                symbol_definitions=symbol_definitions,
                abbreviation_registry=abbreviation_registry,
                ai_recovery_eligible=_scene_allows_ai_recovery(scene),
                evidence_ids=evidence_ids,
                backrender_dir=backrender_dir,
                review_image_dir=review_image_dir,
                reason="NO_SUCCESSFUL_OCSR_CANDIDATE",
            )
            if recovered is not None:
                return recovered
            base.update({"comparison_status": "OCSR_BOTH_FAILED", "stereo_status": "NOT_EVALUATED", "decision_reasons": ["NO_SUCCESSFUL_OCSR_CANDIDATE"]})
            package = _review_package(structure_id, segment_id, candidate_a, candidate_b, source_crop, context_path, figure_path, crop, segment, mapping, symbol_definitions, None, None)
            ai_record, back_record, queue = _human_queue_without_ai(base, package, "OCSR_BOTH_FAILED")
            return base, {"structure_id": structure_id, "comparison_status": "OCSR_BOTH_FAILED", "candidate_ids": [], "rdkit": None}, ai_record, back_record, queue, _provenance(structure_id, segment, evidence_ids, "No successful OCSR candidate was available."), []

        symbol_blockers = [
            *_symbol_blockers(symbol_definitions),
            *_visual_symbol_blockers(symbol_observations, target),
        ]
        if symbol_blockers:
            base.update({"comparison_status": "REVIEW_REQUIRED", "stereo_status": "NOT_EVALUATED", "decision_reasons": symbol_blockers})
            package = _review_package(
                structure_id,
                segment_id,
                candidate_a,
                candidate_b,
                source_crop,
                context_path,
                figure_path,
                crop,
                segment,
                mapping,
                symbol_definitions,
                None,
                None,
            )
            package["symbol_observations"] = symbol_observations
            ai_record, back_record, queue = _human_queue_without_ai(base, package, "SYMBOL_DEFINITION_REVIEW")
            return base, {"structure_id": structure_id, "comparison_status": "REVIEW_REQUIRED", "candidate_ids": [base["candidate_a_id"], base["candidate_b_id"]], "rdkit": None, "symbol_definitions": symbol_definitions, "symbol_observations": symbol_observations}, ai_record, back_record, queue, _provenance(structure_id, segment, evidence_ids, "Symbol evidence is unresolved or conflicts with an OCSR wildcard; no SMILES mutation was attempted."), []

        comparison = self.rdkit_comparator.compare([item for item in (candidate_a, candidate_b) if item is not None])
        if comparison.status != "SUCCESS":
            base.update({"comparison_status": "RDKIT_UNAVAILABLE", "stereo_status": "NOT_EVALUATED", "decision_reasons": [str(comparison.error_code or "RDKIT_UNAVAILABLE")]})
            package = _review_package(structure_id, segment_id, candidate_a, candidate_b, source_crop, context_path, figure_path, crop, segment, mapping, symbol_definitions, None, None)
            ai_record, back_record, queue = _human_queue_without_ai(base, package, "RDKIT_UNAVAILABLE")
            issue = {"code": str(comparison.error_code or "RDKIT_UNAVAILABLE"), "message": str(comparison.error_message or "RDKit comparison failed."), "severity": "WARNING", "details": {"segment_id": segment_id}}
            return base, {"structure_id": structure_id, "comparison_status": "RDKIT_UNAVAILABLE", "candidate_ids": [base["candidate_a_id"], base["candidate_b_id"]], "rdkit": None}, ai_record, back_record, queue, _provenance(structure_id, segment, evidence_ids, "RDKit comparison unavailable; formal selection withheld."), [issue]

        analyzed = {str(item.get("candidate_id")): item for item in comparison.candidates}
        if _is_nondefinite_scope_template(scene, crop, symbol_definitions, candidate_a, candidate_b, analyzed):
            return _nondefinite_template_record(
                base=base,
                segment=segment,
                candidate_a=candidate_a,
                candidate_b=candidate_b,
                analyzed=analyzed,
                comparison=comparison,
                evidence_ids=evidence_ids,
            )
        if _ai_vision_recovery_needed(candidate_a, candidate_b, analyzed):
            recovered = self._recover_ai_vision_candidate(
                base=base,
                segment=segment,
                crop=crop,
                source_crop=source_crop,
                context_path=context_path,
                figure_path=figure_path,
                mapping=mapping,
                symbol_definitions=symbol_definitions,
                abbreviation_registry=abbreviation_registry,
                ai_recovery_eligible=_scene_allows_ai_recovery(scene),
                evidence_ids=evidence_ids,
                backrender_dir=backrender_dir,
                review_image_dir=review_image_dir,
                reason="OCSR_INVALID_OR_OPEN_FRAGMENT",
            )
            if recovered is not None:
                return recovered
        render_paths = _save_renders(analyzed, backrender_dir)
        a_analysis = analyzed.get(str(base["candidate_a_id"])) if base["candidate_a_id"] else None
        b_analysis = analyzed.get(str(base["candidate_b_id"])) if base["candidate_b_id"] else None
        if candidate_a is not None and a_analysis is not None:
            candidate_a = {**candidate_a, "_canonical_smiles": a_analysis.get("canonical_smiles")}
        if candidate_b is not None and b_analysis is not None:
            candidate_b = {**candidate_b, "_canonical_smiles": b_analysis.get("canonical_smiles")}
        pair = comparison.pair_comparison
        status, selected_candidate, canonical, stereo_status, reasons = _deterministic_decision(candidate_a, candidate_b, a_analysis, b_analysis, pair)
        graph_status = _candidate_graph_status(candidate_a, candidate_b, a_analysis, b_analysis, pair)
        base.update({"comparison_status": status, "candidate_graph_status": graph_status, "selected_candidate_id": selected_candidate, "selected_smiles": _raw_for(selected_candidate, candidate_a, candidate_b), "canonical_smiles": canonical, "rdkit_parse_pass": bool(a_analysis and a_analysis.get("parse_pass")) and (b_analysis is None or bool(b_analysis.get("parse_pass"))), "connectivity_pass": status in {"DUAL_OCSR_EXACT_PASS", "DUAL_OCSR_ISOMORPHIC_PASS", "SINGLE_PRIMARY_RDKIT_PARSE_PASS"} and "WILDCARD_ATOM_PRESENT" not in reasons, "stereo_status": stereo_status, "decision_reasons": reasons})
        review_image = make_side_by_side_review(source_crop, render_paths.get(str(base["candidate_a_id"])), render_paths.get(str(base["candidate_b_id"])), review_image_dir / f"{_safe(segment_id)}.png") if self.settings.render_review_images else None
        package = _review_package(structure_id, segment_id, candidate_a, candidate_b, source_crop, context_path, figure_path, crop, segment, mapping, symbol_definitions, pair, review_image)
        if status in {"DUAL_OCSR_EXACT_PASS", "DUAL_OCSR_ISOMORPHIC_PASS"}:
            base.update({"selection_source": "DUAL_OCSR", "release_to_final": True, "ai_review_status": "NOT_REQUESTED", "backrender_review_status": "NOT_REQUESTED"})
            queue = None
            ai_record = _ai_record(structure_id, "NOT_REQUESTED", package, None, {"A": base["candidate_a_id"], "B": base["candidate_b_id"]})
            back_record = _backrecord(structure_id, "NOT_REQUESTED", None, None)
        elif status == "SINGLE_PRIMARY_RDKIT_PARSE_PASS":
            # The primary candidate is promoted only to RDKit validation and
            # the mandatory blinded visual gate.  It is deliberately not an
            # automatic final selection and cannot bypass that later gate.
            base.update({"selection_source": "MOLSCRIBE_PRIMARY", "release_to_final": False, "ai_review_status": "NOT_REQUESTED", "backrender_review_status": "NOT_REQUESTED", "human_review_status": "NOT_REVIEWED"})
            if self.settings.audit_existing_ocsr_candidates:
                if self.settings.allow_ai_vision_repair_after_visual_mismatch:
                    repaired = self._recover_ai_vision_candidate(
                        base=base,
                        segment=segment,
                        crop=crop,
                        source_crop=source_crop,
                        context_path=context_path,
                        figure_path=figure_path,
                        mapping=mapping,
                        symbol_definitions=symbol_definitions,
                        abbreviation_registry=abbreviation_registry,
                        ai_recovery_eligible=_scene_allows_ai_recovery(scene),
                        evidence_ids=evidence_ids,
                        backrender_dir=backrender_dir,
                        review_image_dir=review_image_dir,
                        reason="MOLSCRIBE_VISUAL_MISMATCH",
                        proposal_optional=True,
                    )
                    if repaired is not None:
                        return repaired
                # Codex may examine this one archived MolScribe candidate and
                # accept or reject it.  A repair proposal is available only
                # through the explicit, source-bound path above.
                ai_record, back_record, queue = self._review_nonautomatic(
                    base,
                    package,
                    "MOLSCRIBE_PRIMARY_VISUAL_AUDIT",
                    render_paths,
                    allowed_actions=frozenset({"SELECT_A", "NEITHER_MATCHES", "EVIDENCE_INSUFFICIENT"}),
                )
            else:
                queue = None
                ai_record = _ai_record(structure_id, "NOT_REQUESTED", package, None, {"A": base["candidate_a_id"], "B": base["candidate_b_id"]})
                back_record = _backrecord(structure_id, "NOT_REQUESTED", None, None)
        elif status == "SECONDARY_MODEL_REQUIRED":
            unavailable = _secondary_unavailable(target)
            target_status = _secondary_status(target)
            unavailable_reason = "SECONDARY_MODEL_DISABLED_BY_POLICY" if target_status == "SECONDARY_MODEL_DISABLED_BY_POLICY" else "SECONDARY_MODEL_UNAVAILABLE"
            base.update({"secondary_escalation_required": True, "secondary_escalation_reasons": list(dict.fromkeys([*base["secondary_escalation_reasons"], *reasons, *([unavailable_reason] if unavailable else [])])), "secondary_model_status": target_status if unavailable else "NOT_REQUESTED"})
            ai_record, back_record, queue = _human_queue_without_ai(base, package, status)
        elif graph_status in {"DUAL_CANDIDATE_GRAPH_CONFLICT", "DUAL_CANDIDATE_CONNECTIVITY_AGREEMENT_STEREO_CONFLICT"}:
            # The multimodal reviewer sees only two already archived choices.
            # It cannot create a third SMILES and is not invoked for a lone
            # candidate, a parse failure, or a missing crop.
            ai_record, back_record, queue = self._review_nonautomatic(base, package, status, render_paths)
        else:
            ai_record, back_record, queue = _human_queue_without_ai(base, package, status)
        comparison_record = {"structure_id": structure_id, "segment_id": segment_id, "candidate_a_id": base["candidate_a_id"], "candidate_b_id": base["candidate_b_id"], "comparison_status": status, "candidate_graph_status": graph_status, "rdkit_version": comparison.rdkit_version, "candidate_diagnostics": comparison.candidates, "pair_comparison": pair, "symbol_definitions": symbol_definitions, "symbol_observations": symbol_observations, "backrender_paths": {key: str(value) for key, value in render_paths.items()}, "review_image_path": str(review_image) if review_image else None}
        evidence = _provenance(structure_id, segment, evidence_ids, "RDKit parsed raw candidates and archived the candidate backrenders without repairing a SMILES string.")
        return base, comparison_record, ai_record, back_record, queue, evidence, []

    def _recover_ai_vision_candidate(
        self,
        *,
        base: dict[str, Any],
        segment: dict[str, Any] | None,
        crop: dict[str, Any] | None,
        source_crop: Path | None,
        context_path: Path | None,
        figure_path: Path | None,
        mapping: dict[str, Any] | None,
        symbol_definitions: list[dict[str, Any]],
        abbreviation_registry: dict[str, Any] | None,
        ai_recovery_eligible: bool,
        evidence_ids: list[str],
        backrender_dir: Path,
        review_image_dir: Path,
        reason: str,
        proposal_optional: bool = False,
    ) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any] | None, list[dict[str, Any]], list[dict[str, Any]]] | None:
        """Admit an explicitly authorized, source-hash-bound AI proposal.

        This is intentionally a *candidate recovery* path.  It cannot change
        a release flag: the generated graph is parsed by pinned RDKit and then
        must undergo the normal independent blinded visual and stereo stages.
        """
        if not self.settings.allow_ai_vision_candidate_recovery or not ai_recovery_eligible or source_crop is None:
            return None
        package = _ai_vision_proposal_package(
            base=base,
            source_crop=source_crop,
            context_path=context_path,
            figure_path=figure_path,
            crop=crop,
            segment=segment,
            mapping=mapping,
            abbreviation_registry=abbreviation_registry,
            reason=reason,
        )
        try:
            decision = self.ai_reviewer.review(package)
        except Exception as exc:
            decision = None
            base["decision_reasons"].append(f"AI_VISION_PROVIDER_ERROR:{type(exc).__name__}")
        if decision is None or decision.action != "AI_PROPOSED_CANDIDATE":
            if proposal_optional:
                return None
            base.update(
                {
                    "comparison_status": "REVIEW_REQUIRED",
                    "candidate_graph_status": "NO_VALID_CANDIDATE",
                    "selected_candidate_id": None,
                    "selected_smiles": None,
                    "canonical_smiles": None,
                    "selection_source": "NONE",
                    "connectivity_pass": False,
                    "stereo_status": "NOT_EVALUATED",
                    "ai_review_status": "AI_EVIDENCE_INSUFFICIENT" if decision is not None else "AI_AUDIT_REQUESTED",
                    "backrender_review_status": "NOT_REQUESTED",
                    "human_review_status": "HUMAN_REVIEW_REQUIRED",
                    "decision_reasons": [*base["decision_reasons"], reason, "AI_VISION_CANDIDATE_REQUIRED"],
                }
            )
            queue = _queue(base, "AI_VISION_CANDIDATE_REQUIRED", package)
            return (
                base,
                {"structure_id": base["structure_id"], "comparison_status": "REVIEW_REQUIRED", "candidate_ids": [], "rdkit": None, "recovery_reason": reason},
                _ai_record(base["structure_id"], base["ai_review_status"], package, decision, {"A": None, "B": None}),
                _backrecord(base["structure_id"], "NOT_REQUESTED", None, None),
                queue,
                _provenance(base["structure_id"], segment, evidence_ids, "No source-bound AI vision structure proposal was available after OCSR failure."),
                [],
            )

        if reason == "MOLSCRIBE_VISUAL_MISMATCH" and (not decision.visible_evidence or not decision.mismatch_locations):
            base.update(
                {
                    "comparison_status": "REVIEW_REQUIRED",
                    "candidate_graph_status": "NO_VALID_CANDIDATE",
                    "selected_candidate_id": None,
                    "selected_smiles": None,
                    "canonical_smiles": None,
                    "selection_source": "NONE",
                    "connectivity_pass": False,
                    "stereo_status": "NOT_EVALUATED",
                    "ai_review_status": "AI_REVIEW_CONFLICT",
                    "backrender_review_status": "NOT_REQUESTED",
                    "human_review_status": "HUMAN_REVIEW_REQUIRED",
                    "decision_reasons": [*base["decision_reasons"], "MOLSCRIBE_VISUAL_MISMATCH", "AI_REPAIR_REQUIRES_VISIBLE_MISMATCH_EVIDENCE"],
                }
            )
            queue = _queue(base, "AI_REPAIR_REQUIRES_VISIBLE_MISMATCH_EVIDENCE", package)
            return (
                base,
                {"structure_id": base["structure_id"], "comparison_status": "REVIEW_REQUIRED", "candidate_ids": [], "rdkit": None, "recovery_reason": reason},
                _ai_record(base["structure_id"], "AI_REVIEW_CONFLICT", package, decision, {"A": None, "B": None}),
                _backrecord(base["structure_id"], "NOT_REQUESTED", None, None),
                queue,
                _provenance(base["structure_id"], segment, evidence_ids, "AI repair lacked source-local visual mismatch evidence and was blocked."),
                [],
            )

        source_hash = sha256_file(source_crop)
        if decision.source_image_sha256 != source_hash:
            base.update(
                {
                    "comparison_status": "REVIEW_REQUIRED",
                    "candidate_graph_status": "NO_VALID_CANDIDATE",
                    "selected_candidate_id": None,
                    "selected_smiles": None,
                    "canonical_smiles": None,
                    "selection_source": "NONE",
                    "connectivity_pass": False,
                    "stereo_status": "NOT_EVALUATED",
                    "ai_review_status": "AI_REVIEW_CONFLICT",
                    "backrender_review_status": "NOT_REQUESTED",
                    "human_review_status": "HUMAN_REVIEW_REQUIRED",
                    "decision_reasons": [*base["decision_reasons"], "AI_VISION_SOURCE_IMAGE_HASH_MISMATCH"],
                }
            )
            queue = _queue(base, "AI_VISION_SOURCE_IMAGE_HASH_MISMATCH", package)
            return (
                base,
                {"structure_id": base["structure_id"], "comparison_status": "REVIEW_REQUIRED", "candidate_ids": [], "rdkit": None},
                _ai_record(base["structure_id"], "AI_REVIEW_CONFLICT", package, decision, {"A": None, "B": None}),
                _backrecord(base["structure_id"], "NOT_REQUESTED", None, None),
                queue,
                _provenance(base["structure_id"], segment, evidence_ids, "AI vision proposal source image hash did not match the gated crop."),
                [],
            )

        candidate_id = f"{base['structure_id']}:CodexVision:{sha256_value({'smiles': decision.proposed_smiles, 'source': source_hash})[:16]}"
        candidate = {
            "candidate_id": candidate_id,
            "provenance_id": f"ai-vision-proposal-{sha256_value({'structure_id': base['structure_id'], 'source': source_hash, 'smiles': decision.proposed_smiles})[:16]}",
            "model_name": "AI_VISION_REPAIR" if reason == "MOLSCRIBE_VISUAL_MISMATCH" else "AI_VISION",
            "preprocess_variant": "SOURCE_CROP",
            "raw_smiles": decision.proposed_smiles,
            "status": "SUCCESS",
            "source_image_sha256": source_hash,
        }
        comparison = self.rdkit_comparator.compare([candidate])
        analyzed = {str(item.get("candidate_id")): item for item in comparison.candidates} if comparison.status == "SUCCESS" else {}
        analysis = analyzed.get(candidate_id)
        anomalies = sorted(set(analysis.get("anomaly_codes", []) if isinstance(analysis, dict) else []))
        invalid = not isinstance(analysis, dict) or analysis.get("parse_pass") is not True or any(code in {"WILDCARD_ATOM_PRESENT", "DUMMY_ATOM_PRESENT"} for code in anomalies)
        if invalid:
            base.update(
                {
                    "comparison_status": "REVIEW_REQUIRED",
                    "candidate_graph_status": "NO_VALID_CANDIDATE",
                    "stereo_status": "NOT_EVALUATED",
                    "ai_review_status": "AI_PROPOSED_CANDIDATE",
                    "backrender_review_status": "NOT_REQUESTED",
                    "human_review_status": "HUMAN_REVIEW_REQUIRED",
                    "decision_reasons": [*base["decision_reasons"], "AI_VISION_PROPOSAL_RDKIT_REJECTED", *anomalies],
                }
            )
            queue = _queue(base, "AI_VISION_PROPOSAL_RDKIT_REJECTED", package)
            return (
                base,
                {"structure_id": base["structure_id"], "comparison_status": "REVIEW_REQUIRED", "candidate_ids": [candidate_id], "rdkit": analysis, "recovery_reason": reason},
                _ai_record(base["structure_id"], "AI_PROPOSED_CANDIDATE", package, decision, {"A": candidate_id, "B": None}),
                _backrecord(base["structure_id"], "NOT_REQUESTED", None, None),
                queue,
                _provenance(base["structure_id"], segment, [*evidence_ids, candidate["provenance_id"]], "AI vision proposal was retained as a failed candidate after pinned RDKit rejected it."),
                [],
            )

        assert isinstance(analysis, dict)
        candidate["_canonical_smiles"] = analysis.get("canonical_smiles")
        render_paths = _save_renders(analyzed, backrender_dir)
        review_image = make_side_by_side_review(source_crop, render_paths.get(candidate_id), None, review_image_dir / f"{_safe(base['segment_id'])}_ai_vision.png") if self.settings.render_review_images else None
        base.update(
            {
                "candidate_a_id": candidate_id,
                "candidate_b_id": None,
                "comparison_status": "AI_VISION_RDKIT_PARSE_PASS",
                "candidate_graph_status": "SINGLE_CANDIDATE_AVAILABLE",
                "selected_candidate_id": candidate_id,
                "selected_smiles": decision.proposed_smiles,
                "canonical_smiles": analysis.get("canonical_smiles"),
                "selection_source": "AI_PROPOSED",
                "rdkit_parse_pass": True,
                "connectivity_pass": True,
                "stereo_status": "UNRESOLVED",
                "ai_review_status": "AI_PROPOSED_CANDIDATE",
                "backrender_review_status": "NOT_REQUESTED",
                # A valid, source-bound AI proposal is a structure candidate
                # at the same pipeline position as an OCSR candidate.  The
                # ordinary RDKit and independent blind-review stages follow;
                # this field must not falsely signal an extra manual gate.
                "human_review_status": "NOT_REVIEWED",
                "release_to_final": False,
                "evidence_refs": list(dict.fromkeys([*base["evidence_refs"], candidate["provenance_id"]])),
                "decision_reasons": [
                    *base["decision_reasons"],
                    *(["MOLSCRIBE_VISUAL_MISMATCH_REPAIR_CANDIDATE"] if reason == "MOLSCRIBE_VISUAL_MISMATCH" else []),
                    "AI_VISION_SOURCE_HASH_VERIFIED",
                    "AI_VISION_RDKIT_PARSE_PASS",
                    "INDEPENDENT_VISUAL_AND_STEREO_REVIEW_REQUIRED",
                ],
            }
        )
        completed_package = _review_package(base["structure_id"], base["segment_id"], candidate, None, source_crop, context_path, figure_path, crop, segment, mapping, symbol_definitions, None, review_image)
        comparison_record = {
            "structure_id": base["structure_id"],
            "segment_id": base["segment_id"],
            "candidate_a_id": candidate_id,
            "candidate_b_id": None,
            "comparison_status": "AI_VISION_RDKIT_PARSE_PASS",
            "candidate_graph_status": "SINGLE_CANDIDATE_AVAILABLE",
            "rdkit_version": comparison.rdkit_version,
            "candidate_diagnostics": comparison.candidates,
            "pair_comparison": None,
            "ai_vision_source_image_sha256": source_hash,
            "review_image_path": str(review_image) if review_image else None,
        }
        return (
            base,
            comparison_record,
            _ai_record(base["structure_id"], "AI_PROPOSED_CANDIDATE", completed_package, decision, {"A": candidate_id, "B": None}),
            _backrecord(base["structure_id"], "NOT_REQUESTED", None, None),
            None,
            _provenance(
                base["structure_id"],
                segment,
                base["evidence_refs"],
                "AI vision proposed a source-hash-bound repair candidate after a documented MolScribe visual mismatch; pinned RDKit parsed it. Independent visual and stereo release gates remain mandatory."
                if reason == "MOLSCRIBE_VISUAL_MISMATCH"
                else "AI vision proposed a source-hash-bound raw candidate; pinned RDKit parsed it. Independent visual and stereo release gates remain mandatory.",
            ),
            [],
        )

    def _review_nonautomatic(
        self,
        base: dict[str, Any],
        package: dict[str, Any],
        reason: str,
        render_paths: dict[str, Path] | None = None,
        allowed_actions: frozenset[str] | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        decision = None
        error = None
        try:
            decision = self.ai_reviewer.review(package)
        except Exception as exc:
            error = f"AI_REVIEW_PROVIDER_ERROR:{type(exc).__name__}"
        if decision is not None and allowed_actions is not None and decision.action not in allowed_actions:
            error = "AI_REVIEW_ACTION_OUT_OF_SCOPE"
            decision = None
        if decision is None or error:
            if error:
                base["ai_review_status"] = "AI_REVIEW_CONFLICT"
                base["decision_reasons"].append(error)
            else:
                base["ai_review_status"] = "NOT_REQUESTED"
            base["backrender_review_status"] = "NOT_REQUESTED"
            base["human_review_status"] = "HUMAN_REVIEW_REQUIRED"
            queue = _queue(base, reason, package)
            return _ai_record(base["structure_id"], base["ai_review_status"], package, None, {"A": base["candidate_a_id"], "B": base["candidate_b_id"]}), _backrecord(base["structure_id"], "NOT_REQUESTED", None, None), queue
        ai_status = {
            "SELECT_A": "AI_SELECTED_A",
            "SELECT_B": "AI_SELECTED_B",
            "BOTH_EQUIVALENT": "AI_BOTH_EQUIVALENT",
            "NEITHER_MATCHES": "AI_NEITHER_MATCHES",
            "AI_PROPOSED_CANDIDATE": "AI_PROPOSED_CANDIDATE",
            "EVIDENCE_INSUFFICIENT": "AI_EVIDENCE_INSUFFICIENT",
        }[decision.action]
        base["ai_review_status"] = ai_status
        base["decision_reasons"].append(f"AI_ACTION_{decision.action}")
        if decision.action in {"SELECT_A", "SELECT_B", "BOTH_EQUIVALENT"}:
            chosen = base["candidate_a_id"] if decision.action in {"SELECT_A", "BOTH_EQUIVALENT"} else base["candidate_b_id"]
            base["selected_candidate_id"] = chosen
            base["selection_source"] = "AI_SELECTED"
            base["selected_smiles"] = package["candidate_a"]["raw_smiles"] if chosen == base["candidate_a_id"] and package.get("candidate_a") else package.get("candidate_b", {}).get("raw_smiles") if package.get("candidate_b") else None
            base["canonical_smiles"] = package["candidate_a"].get("canonical_smiles") if chosen == base["candidate_a_id"] and package.get("candidate_a") else package.get("candidate_b", {}).get("canonical_smiles") if package.get("candidate_b") else None
        elif decision.action in {"NEITHER_MATCHES", "EVIDENCE_INSUFFICIENT"}:
            # A Codex rejection only blocks the archived candidate.  It does
            # not infer, repair, or substitute any graph from the crop.
            base.update(
                {
                    "selected_candidate_id": None,
                    "selected_smiles": None,
                    "canonical_smiles": None,
                    "selection_source": "NONE",
                    "connectivity_pass": False,
                    "stereo_status": "NOT_EVALUATED",
                }
            )
            base["decision_reasons"].append("AI_AUDIT_REJECTED_ARCHIVED_CANDIDATE")
        elif decision.action == "AI_PROPOSED_CANDIDATE":
            base["selection_source"] = "AI_PROPOSED"
            base["decision_reasons"].append("AI_PROPOSED_SMILES_FORBIDDEN_NONSTRUCTURAL_ESCALATION")
        # AI remains supplemental even if an external reviewer selected an archived candidate.
        base["release_to_final"] = False
        base["human_review_status"] = "HUMAN_REVIEW_REQUIRED"
        back_decision = None
        if base["selected_candidate_id"] is not None and decision.needs_second_review:
            second_package = {"structure_id": base["structure_id"], "source_crop_path": package.get("source_crop_path"), "selected_label": "A" if base["selected_candidate_id"] == base["candidate_a_id"] else "B", "selected_backrender_path": (str(render_paths.get(str(base["selected_candidate_id"]))) if render_paths and render_paths.get(str(base["selected_candidate_id"])) else None), "review_image_path": package.get("review_image_path"), "role": package.get("reaction_role"), "compound_label": package.get("compound_label")}
            try:
                back_decision = self.backrender_reviewer.review(second_package)
            except Exception as exc:
                base["decision_reasons"].append(f"BACKRENDER_REVIEW_PROVIDER_ERROR:{type(exc).__name__}")
        back_status = _apply_backrender(base, back_decision)
        queue = _queue(base, reason, package)
        return _ai_record(base["structure_id"], ai_status, package, decision, {"A": base["candidate_a_id"], "B": base["candidate_b_id"]}), _backrecord(base["structure_id"], back_status, back_decision, package.get("review_image_path")), queue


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


def _common_document_id(values: dict[str, dict[str, Any]]) -> str:
    ids = {str(value.get("document_id")) for value in values.values() if value.get("document_id") is not None}
    if len(ids) != 1:
        raise ValueError("All arbitration input artifacts must have one matching document_id.")
    return ids.pop()


def _pick_two_candidates(target: dict[str, Any] | None) -> list[dict[str, Any]]:
    rows = target.get("candidates", []) if isinstance(target, dict) else []
    successes = [item for item in rows if isinstance(item, dict) and item.get("status") == "SUCCESS" and isinstance(item.get("raw_smiles"), str) and item["raw_smiles"].strip()]
    picked: list[dict[str, Any]] = []
    for model in ("MolScribe", "DECIMER_IMAGE_TRANSFORMER"):
        candidates = [item for item in successes if item.get("model_name") == model]
        if candidates:
            picked.append(sorted(candidates, key=lambda item: (_VARIANT_RANK.get(str(item.get("preprocess_variant")), 99), str(item.get("candidate_id"))))[0])
    return picked


def _randomize_candidate_labels(structure_id: str, candidates: list[dict[str, Any]]) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    if len(candidates) == 0:
        return None, None
    if len(candidates) == 1:
        return candidates[0], None
    left, right = candidates[0], candidates[1]
    if int(sha256_value({"structure_id": structure_id, "ids": sorted([str(left["candidate_id"]), str(right["candidate_id"])])})[-1], 16) % 2:
        left, right = right, left
    return left, right


def _deterministic_decision(a: dict[str, Any] | None, b: dict[str, Any] | None, a_info: dict[str, Any] | None, b_info: dict[str, Any] | None, pair: dict[str, Any] | None) -> tuple[str, str | None, str | None, str, list[str]]:
    if a is None and b is None:
        return "OCSR_BOTH_FAILED", None, None, "NOT_EVALUATED", ["NO_SUCCESSFUL_OCSR_CANDIDATE"]
    parsed_a = bool(a_info and a_info.get("parse_pass"))
    parsed_b = bool(b_info and b_info.get("parse_pass")) if b is not None else False
    if b is None:
        anomalies = sorted(set(a_info.get("anomaly_codes", []) if a_info else []))
        if parsed_a and a is not None and a.get("model_name") == "MolScribe" and (not anomalies or anomalies == ["WILDCARD_ATOM_PRESENT"]):
            # A single MolScribe candidate is allowed to continue into the
            # pinned RDKit/redraw and blinded visual gates even when RDKit
            # reports a risk such as a wildcard atom.  This is a
            # non-releasing hand-off: no SMILES is repaired or promoted, and
            # unresolved Markush/dummy evidence remains blocked by the frozen
            # release policy.  A disabled secondary OCSR model must not stop
            # the required source-versus-backrender evidence from being made.
            reasons = ["MOLSCRIBE_PRIMARY_RDKIT_PARSE_PASS", *anomalies, "MANDATORY_VISUAL_REVIEW_PENDING"]
            if anomalies:
                reasons.append("NONRELEASING_PRIMARY_RISK_ROUTED_TO_VISUAL_REVIEW")
            return "SINGLE_PRIMARY_RDKIT_PARSE_PASS", str(a["candidate_id"]), str(a_info["canonical_smiles"]), "UNRESOLVED", reasons
        if parsed_a:
            reasons = ["ONLY_NONPRIMARY_CANDIDATE_AVAILABLE"] if a is not None and a.get("model_name") != "MolScribe" else (anomalies or ["PRIMARY_CANDIDATE_HIGH_RISK"])
            return "SECONDARY_MODEL_REQUIRED", None, None, "NOT_EVALUATED", reasons
        return "SECONDARY_MODEL_REQUIRED", None, None, "NOT_EVALUATED", ["ONLY_CANDIDATE_RDKIT_PARSE_FAILED"]
    if parsed_a != parsed_b:
        return "SINGLE_VALID_CANDIDATE", None, None, "NOT_EVALUATED", ["ONE_CANDIDATE_RDKIT_PARSE_FAILED"]
    if not parsed_a and not parsed_b:
        return "OCSR_BOTH_FAILED", None, None, "NOT_EVALUATED", ["BOTH_CANDIDATES_RDKIT_PARSE_FAILED"]
    anomalies = sorted(set([*(a_info.get("anomaly_codes", []) if a_info else []), *(b_info.get("anomaly_codes", []) if b_info else [])]))
    if anomalies:
        return "DUAL_OCSR_CONFLICT", None, None, "NOT_EVALUATED", anomalies
    assert pair is not None
    if bool(pair.get("strict_equal")):
        raw_equal = a.get("raw_smiles") == b.get("raw_smiles")
        return ("DUAL_OCSR_EXACT_PASS" if raw_equal else "DUAL_OCSR_ISOMORPHIC_PASS", str(a["candidate_id"]), str(a_info["canonical_smiles"]), "MATCH", ["RDKIT_STRICT_GRAPH_EQUAL"])
    if bool(pair.get("connectivity_equal")):
        return "STEREO_CONFLICT", None, None, "CONFLICT", ["CONNECTIVITY_EQUAL_STEREOCHEMISTRY_DIFFERENT_OR_MISSING"]
    return "DUAL_OCSR_CONFLICT", None, None, "CONFLICT", ["RDKIT_CONNECTIVITY_OR_COMPONENT_DIFFERENCE"]


def _candidate_graph_status(a: dict[str, Any] | None, b: dict[str, Any] | None, a_info: dict[str, Any] | None, b_info: dict[str, Any] | None, pair: dict[str, Any] | None) -> str:
    """Classify candidates by RDKit graph facts, never raw SMILES spelling."""

    parsed_a = bool(a_info and a_info.get("parse_pass"))
    parsed_b = bool(b_info and b_info.get("parse_pass")) if b is not None else False
    if not parsed_a and not parsed_b:
        return "NO_VALID_CANDIDATE"
    if b is None or parsed_a != parsed_b:
        return "SINGLE_CANDIDATE_AVAILABLE"
    if pair is None:
        return "NO_VALID_CANDIDATE"
    if bool(pair.get("strict_equal")):
        return "DUAL_CANDIDATE_GRAPH_AGREEMENT"
    if bool(pair.get("connectivity_equal")):
        return "DUAL_CANDIDATE_CONNECTIVITY_AGREEMENT_STEREO_CONFLICT"
    return "DUAL_CANDIDATE_GRAPH_CONFLICT"


def _human_queue_without_ai(base: dict[str, Any], package: dict[str, Any], reason: str) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    base["ai_review_status"] = "NOT_REQUESTED"
    base["backrender_review_status"] = "NOT_REQUESTED"
    base["human_review_status"] = "HUMAN_REVIEW_REQUIRED"
    queue = _queue(base, reason, package)
    return (
        _ai_record(base["structure_id"], "NOT_REQUESTED", package, None, {"A": base["candidate_a_id"], "B": base["candidate_b_id"]}),
        _backrecord(base["structure_id"], "NOT_REQUESTED", None, None),
        queue,
    )


def _resolved_base(structure_id: str, segment_id: str, segment: dict[str, Any] | None, crop: dict[str, Any] | None, target: dict[str, Any] | None) -> dict[str, Any]:
    refs = []
    for row in (segment, crop, target):
        if isinstance(row, dict):
            refs.extend(str(value) for value in row.get("provenance_ids", []) if isinstance(value, str))
    target_required = bool(target.get("secondary_escalation_required")) if isinstance(target, dict) else False
    target_reasons = [str(value) for value in target.get("secondary_escalation_reasons", []) if isinstance(value, str)] if isinstance(target, dict) else []
    target_status = target.get("secondary_model_status") if isinstance(target, dict) else None
    return {"structure_id": structure_id, "segment_id": segment_id, "compound_label": segment.get("compound_label") if isinstance(segment, dict) else None, "reaction_role": segment.get("reaction_role") if isinstance(segment, dict) and segment.get("reaction_role") in {"reactant", "product", "unknown"} else "unknown", "candidate_a_id": None, "candidate_b_id": None, "comparison_status": "REVIEW_REQUIRED", "candidate_graph_status": "NOT_EVALUATED", "selected_candidate_id": None, "selected_smiles": None, "canonical_smiles": None, "selection_source": "NONE", "rdkit_parse_pass": False, "connectivity_pass": False, "stereo_status": "NOT_EVALUATED", "ai_review_status": "NOT_REQUESTED", "backrender_review_status": "NOT_REQUESTED", "human_review_status": "NOT_REVIEWED", "release_to_final": False, "evidence_refs": list(dict.fromkeys(refs)) or [f"structure-arbitration-{_safe(segment_id)}"], "decision_reasons": [], "secondary_escalation_required": target_required, "secondary_escalation_reasons": target_reasons, "secondary_model_status": target_status if target_status in {"NOT_REQUESTED", "SECONDARY_MODEL_AVAILABLE", "SECONDARY_MODEL_UNAVAILABLE", "SECONDARY_MODEL_DISABLED_BY_POLICY"} else "NOT_REQUESTED"}


def _secondary_unavailable(target: dict[str, Any] | None) -> bool:
    return _secondary_status(target) in {"SECONDARY_MODEL_UNAVAILABLE", "SECONDARY_MODEL_DISABLED_BY_POLICY"}


def _secondary_status(target: dict[str, Any] | None) -> str:
    value = target.get("secondary_model_status") if isinstance(target, dict) else None
    return value if value in {"SECONDARY_MODEL_UNAVAILABLE", "SECONDARY_MODEL_DISABLED_BY_POLICY"} else "NOT_REQUESTED"


def _ai_vision_recovery_needed(a: dict[str, Any] | None, b: dict[str, Any] | None, analyzed: dict[str, dict[str, Any]]) -> bool:
    """Restrict AI generation to an actual OCSR failure, not normal arbitration."""

    candidates = [item for item in (a, b) if item is not None]
    if not candidates:
        return True
    for candidate in candidates:
        analysis = analyzed.get(str(candidate.get("candidate_id")))
        if not isinstance(analysis, dict) or analysis.get("parse_pass") is not True:
            return True
        anomalies = {str(value) for value in analysis.get("anomaly_codes", []) if isinstance(value, str)}
        if "WILDCARD_ATOM_PRESENT" in anomalies or "DUMMY_ATOM_PRESENT" in anomalies:
            return True
    return False


def _scene_allows_ai_recovery(scene: dict[str, Any] | None) -> bool:
    """Keep legacy inputs usable, but require positive eligibility when present."""

    if scene is None:
        return True
    return bool(
        scene.get("selection_status") == "SELECTED_FOR_SEGMENTATION"
        and scene.get("ocsr_eligible") is True
        and scene.get("ai_recovery_eligible") is True
    )


def _is_nondefinite_scope_template(
    scene: dict[str, Any] | None,
    crop: dict[str, Any] | None,
    symbol_definitions: list[dict[str, Any]],
    candidate_a: dict[str, Any] | None,
    candidate_b: dict[str, Any] | None,
    analyzed: dict[str, dict[str, Any]],
) -> bool:
    """Identify a source-meaningful template, never an OCSR failure to repair.

    A wildcard in a normal reaction scene can still be an OCSR miss on a
    visually closed molecule, so it remains eligible for the bounded AI
    recovery route.  A wildcard in a semantically identified Scope scene, or
    one with explicit dummy/open-symbol evidence, instead represents an
    intentionally non-definite template and must not receive a guessed graph.
    """

    special = crop.get("special_type") if isinstance(crop, dict) else None
    if special in {"GENERIC_SCAFFOLD", "OPEN_FRAGMENT"}:
        return True
    if any(item.get("role") == "DUMMY_ATOM" for item in symbol_definitions if isinstance(item, dict)):
        return True
    wildcard = False
    for candidate in (candidate_a, candidate_b):
        if not isinstance(candidate, dict):
            continue
        analysis = analyzed.get(str(candidate.get("candidate_id")))
        anomalies = set(analysis.get("anomaly_codes", []) if isinstance(analysis, dict) else [])
        wildcard = wildcard or bool({"WILDCARD_ATOM_PRESENT", "DUMMY_ATOM_PRESENT"} & {str(value) for value in anomalies})
    return bool(scene and scene.get("scene_kind") == "SCOPE_SCENE" and wildcard)


def _nondefinite_template_record(
    *,
    base: dict[str, Any],
    segment: dict[str, Any] | None,
    candidate_a: dict[str, Any] | None,
    candidate_b: dict[str, Any] | None,
    analyzed: dict[str, dict[str, Any]],
    comparison: Any,
    evidence_ids: list[str],
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any], None, list[dict[str, Any]], list[dict[str, Any]]]:
    """Archive a Markush/template candidate without creating a review request.

    The raw OCSR candidate remains visible in the candidate and comparison
    sidecars.  It is deliberately not selected as a molecular graph, so it
    cannot enter RDKit validation, blind review, Reaction Graph, or CSV.
    """

    anomaly_codes = sorted(
        {
            str(code)
            for row in analyzed.values()
            if isinstance(row, dict)
            for code in row.get("anomaly_codes", [])
            if isinstance(code, str)
        }
    )
    parsed = any(bool(row.get("parse_pass")) for row in analyzed.values() if isinstance(row, dict))
    base.update(
        {
            "comparison_status": "REVIEW_REQUIRED",
            "candidate_graph_status": "SINGLE_CANDIDATE_AVAILABLE" if parsed else "NO_VALID_CANDIDATE",
            "selected_candidate_id": None,
            "selected_smiles": None,
            "canonical_smiles": None,
            "selection_source": "NONE",
            "rdkit_parse_pass": parsed,
            "connectivity_pass": False,
            "stereo_status": "NOT_EVALUATED",
            "ai_review_status": "NOT_REQUESTED",
            "backrender_review_status": "NOT_REQUESTED",
            "human_review_status": "NOT_REVIEWED",
            "release_to_final": False,
            "decision_reasons": ["SCOPE_TEMPLATE_PARTIAL_NONDEFINITE", *anomaly_codes, "AI_VISION_RECOVERY_NOT_REQUESTED"],
        }
    )
    comparison_record = {
        "structure_id": base["structure_id"],
        "segment_id": base["segment_id"],
        "candidate_a_id": base["candidate_a_id"],
        "candidate_b_id": base["candidate_b_id"],
        "comparison_status": "REVIEW_REQUIRED",
        "candidate_graph_status": base["candidate_graph_status"],
        "rdkit_version": getattr(comparison, "rdkit_version", None),
        "candidate_diagnostics": getattr(comparison, "candidates", []),
        "pair_comparison": getattr(comparison, "pair_comparison", None),
        "template_status": "NONDEFINITE_SCOPE_TEMPLATE",
    }
    return (
        base,
        comparison_record,
        _ai_record(base["structure_id"], "NOT_REQUESTED", {}, None, {"A": base["candidate_a_id"], "B": base["candidate_b_id"]}),
        _backrecord(base["structure_id"], "NOT_REQUESTED", None, None),
        None,
        _provenance(base["structure_id"], segment, evidence_ids, "A semantically identified Scope template contained a wildcard/open fragment. The raw candidate was archived as non-definite; no AI graph proposal was requested."),
        [],
    )


def _load_ai_vision_abbreviation_registry(path: Path | None) -> dict[str, Any] | None:
    """Load only fixed, source-visible abbreviations permitted for proposals.

    This deliberately differs from the ordinary display-abbreviation registry:
    it is a small versioned allow-list supplied to the external reviewer as
    evidence.  The model must not derive an expansion from chemical knowledge
    or from a label that is absent from the source crop.
    """

    if path is None:
        return None
    value = load_json(path)
    if not isinstance(value, dict):
        raise ValueError("AI vision abbreviation registry must be a JSON object.")
    registry_id = value.get("registry_id")
    registry_version = value.get("registry_version")
    rows = value.get("allowed_abbreviations")
    if not isinstance(registry_id, str) or not registry_id or not isinstance(registry_version, str) or not registry_version or not isinstance(rows, list):
        raise ValueError("AI vision abbreviation registry requires registry_id, registry_version, and allowed_abbreviations.")
    allowed: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Every AI vision abbreviation registry entry must be an object.")
        canonical = row.get("canonical_abbreviation")
        variants = row.get("display_variants")
        kind = row.get("kind")
        expansion = row.get("expansion_smiles")
        visual_description = row.get("visual_expansion_description")
        policy = row.get("expansion_policy")
        if (
            not isinstance(canonical, str)
            or not canonical
            or canonical.casefold() in seen
            or not isinstance(variants, list)
            or not variants
            or any(not isinstance(item, str) or not item for item in variants)
            or kind not in {"ATTACHED_FRAGMENT", "DISCRETE_COUNTERION"}
            or not isinstance(expansion, str)
            or not expansion
            or not isinstance(visual_description, str)
            or not visual_description
            or policy != "FIXED_VISIBLE_ABBREVIATION_ONLY"
        ):
            raise ValueError("Invalid AI vision abbreviation registry entry.")
        seen.add(canonical.casefold())
        allowed.append(
            {
                "canonical_abbreviation": canonical,
                "display_variants": list(variants),
                "kind": kind,
                "expansion_smiles": expansion,
                "visual_expansion_description": visual_description,
                "expansion_policy": policy,
            }
        )
    return {
        "registry_id": registry_id,
        "registry_version": registry_version,
        "source_path": str(path.resolve()),
        "source_sha256": sha256_file(path),
        "allowed_abbreviation_expansions": allowed,
    }


def _ai_vision_proposal_package(
    *,
    base: dict[str, Any],
    source_crop: Path,
    context_path: Path | None,
    figure_path: Path | None,
    crop: dict[str, Any] | None,
    segment: dict[str, Any] | None,
    mapping: dict[str, Any] | None,
    abbreviation_registry: dict[str, Any] | None,
    reason: str,
) -> dict[str, Any]:
    """Source-first request for a permitted AI recovery candidate.

    It intentionally contains no OCSR string, RDKit result, or release state
    so the proposal model cannot anchor on a prior model failure.
    """

    images = []
    for role, path in (("structure_crop", source_crop), ("context_crop", context_path), ("original_figure", figure_path)):
        if path is not None and path.is_file():
            images.append({"role": role, "path": str(path.resolve()), "sha256": sha256_file(path)})
    return {
        "proposal_contract": "chem_workflow.ai_vision_structure_proposal",
        "proposal_version": "1.0.0",
        "structure_id": base["structure_id"],
        "segment_id": base["segment_id"],
        "structure_context": {
            "compound_label": base.get("compound_label"),
            "reaction_role": base.get("reaction_role"),
            "mapping_evidence": mapping or {},
            "crop_qc": {"status": crop.get("status") if isinstance(crop, dict) else None},
            "source_bbox": segment.get("bbox_page") if isinstance(segment, dict) else None,
        },
        "recovery_trigger": reason,
        "images": images,
        "allowed_abbreviation_registry": abbreviation_registry,
        "instructions": [
            "Inspect the supplied source images before writing a molecular graph.",
            *(["MolScribe emitted an archived candidate that Codex visually found inconsistent with this crop. Identify the visible mismatch before proposing a replacement candidate; do not edit that archived candidate in place."] if reason == "MOLSCRIBE_VISUAL_MISMATCH" else []),
            "Return a proposed raw SMILES only when the entire displayed species is closed and unambiguous. Do not invent R/Ar groups, omitted atoms, or any abbreviation absent from the supplied registry. A charge or counterion may be represented only when it is visible in the source or specified by a source-visible fixed registry entry. Do not invent stereochemistry or bonds.",
            "You may expand only a visible abbreviation included in allowed_abbreviation_registry, exactly according to its fixed expansion. Any other abbreviation, Markush placeholder, open attachment, or unreadable bond requires EVIDENCE_INSUFFICIENT and no proposed_smiles.",
            "Bind the response to the SHA-256 of structure_crop and set structure_completeness to CLOSED_STRUCTURE_CONFIRMED only when the source crop is complete.",
            "This is a non-releasing candidate proposal. It will be checked by pinned RDKit and a separate blinded visual/stereo review.",
        ],
        "response_contract": {
            "allowed_actions": ["AI_PROPOSED_CANDIDATE", "EVIDENCE_INSUFFICIENT"],
            "proposal_requires": ["proposed_smiles", "source_image_sha256", "structure_completeness=CLOSED_STRUCTURE_CONFIRMED", "needs_second_review=true"],
            "forbidden": ["release_to_graph", "release_to_csv", "candidate_selection"],
        },
    }


def _source_crop(crop: dict[str, Any] | None, segment: dict[str, Any] | None) -> Path | None:
    for value in ((crop or {}).get("selected_crop_path"), (segment or {}).get("structure_crop_path"), (segment or {}).get("bbox_crop_path")):
        path = _path_or_none(value)
        if path is not None:
            return path
    return None


def _path_or_none(value: object) -> Path | None:
    if not isinstance(value, str) or not value:
        return None
    path = Path(value)
    return path.resolve() if path.is_file() else None


def _save_renders(analyzed: dict[str, dict[str, Any]], directory: Path) -> dict[str, Path]:
    paths: dict[str, Path] = {}
    for candidate_id, value in analyzed.items():
        encoded = value.get("backrender_png_base64")
        if not isinstance(encoded, str):
            continue
        path = directory / f"{_safe(candidate_id)}.png"
        try:
            paths[candidate_id] = save_backrender(encoded, path)
        except Exception:
            continue
    return paths


def _raw_for(candidate_id: str | None, a: dict[str, Any] | None, b: dict[str, Any] | None) -> str | None:
    for candidate in (a, b):
        if candidate and candidate.get("candidate_id") == candidate_id:
            return candidate.get("raw_smiles") if isinstance(candidate.get("raw_smiles"), str) else None
    return None


def _review_package(structure_id: str, segment_id: str, a: dict[str, Any] | None, b: dict[str, Any] | None, source_crop: Path | None, context_crop: Path | None, figure: Path | None, crop: dict[str, Any] | None, segment: dict[str, Any] | None, mapping: dict[str, Any] | None, symbol_definitions: list[dict[str, Any]], rdkit_pair: dict[str, Any] | None, review_image: Path | None) -> dict[str, Any]:
    def candidate(value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is None:
            return None
        return {"raw_smiles": value.get("raw_smiles"), "canonical_smiles": value.get("_canonical_smiles")}
    return {"structure_id": structure_id, "segment_id": segment_id, "candidate_a": candidate(a), "candidate_b": candidate(b), "source_crop_path": str(source_crop) if source_crop else None, "context_crop_path": str(context_crop) if context_crop else None, "figure_path": str(figure) if figure else None, "review_image_path": str(review_image) if review_image else None, "crop_qc": crop or {}, "reaction_role": segment.get("reaction_role") if isinstance(segment, dict) else "unknown", "compound_label": segment.get("compound_label") if isinstance(segment, dict) else None, "mapping_evidence": mapping or {}, "symbol_definitions": symbol_definitions, "rdkit_comparison": rdkit_pair}


def _symbol_blockers(symbols: list[dict[str, Any]]) -> list[str]:
    """Return only conservative evidence gates; never repair candidate SMILES."""

    reasons: list[str] = []
    for item in symbols:
        role = item.get("role")
        status = item.get("status")
        wildcard = item.get("ocsr_wildcard_detected") is True
        if role == "STEREOCENTER_MARKER" and wildcard:
            reasons.append("OCSR_WILDCARD_CONFLICTS_STEREOCENTER_MARKER")
        elif role == "DUMMY_ATOM":
            reasons.append("DUMMY_ATOM_MARKUSH_ROUTE_NONDEFINITE")
        elif status in {"DEFINITION_NOT_FOUND", "DEFINITION_CONFLICT", "GEOMETRY_REQUIRED", "UNRESOLVED"}:
            reasons.append(f"SYMBOL_{status}")
    return sorted(set(reasons))


def _visual_symbol_blockers(observations: list[dict[str, Any]], target: dict[str, Any] | None) -> list[str]:
    """Gate raw visual evidence when arbitration is invoked without the resolver.

    Visual geometry may prove that a glyph is an annotation or an endpoint, but
    cannot prove a text definition or a molecular graph.  Therefore only an
    annotation is non-blocking here.  The normal resolver remains the preferred
    route because it can bind an explicit ``where R = ...`` provenance record.
    """

    raw_candidates = target.get("candidates", []) if isinstance(target, dict) else []
    has_ocsr_wildcard = any(
        isinstance(candidate, dict)
        and isinstance(candidate.get("raw_smiles"), str)
        and re.search(r"(?:\[\*\]|\*)", str(candidate["raw_smiles"]))
        for candidate in raw_candidates
    )
    reasons: list[str] = []
    for item in observations:
        status = str(item.get("geometry_status") or "GEOMETRY_REQUIRED")
        if status == "ANNOTATION_SYMBOL":
            continue
        if status == "STEREOCENTER_MARKER":
            if has_ocsr_wildcard:
                reasons.append("OCSR_WILDCARD_CONFLICTS_STEREOCENTER_MARKER")
            continue
        if status == "OPEN_CONNECTION_SYMBOL":
            reasons.append("OPEN_CONNECTION_SYMBOL_REQUIRES_TEXT_DEFINITION")
            continue
        reasons.append("SYMBOL_GEOMETRY_REQUIRED")
    return sorted(set(reasons))


def _symbol_evidence_refs(symbols: list[dict[str, Any]]) -> list[str]:
    refs: list[str] = []
    for item in symbols:
        for provenance in item.get("provenance", []) if isinstance(item.get("provenance"), list) else []:
            if isinstance(provenance, dict) and isinstance(provenance.get("evidence_ref"), str):
                refs.append(provenance["evidence_ref"])
    return list(dict.fromkeys(refs))


def _ai_record(structure_id: str, status: str, package: dict[str, Any], decision: Any, candidate_labels: dict[str, str | None]) -> dict[str, Any]:
    return {
        "structure_id": structure_id,
        "review_status": status,
        "used_for_release": False,
        "candidate_labels": candidate_labels,
        "action": decision.action if decision else None,
        "confidence": decision.confidence if decision else None,
        "visible_evidence": decision.visible_evidence if decision else [],
        "mismatch_locations": decision.mismatch_locations if decision else [],
        "notes": decision.notes if decision else None,
        "review_image_path": package.get("review_image_path"),
        "proposal_raw_smiles_sha256": sha256_value(decision.proposed_smiles) if decision and isinstance(decision.proposed_smiles, str) else None,
        "proposal_source_image_sha256": decision.source_image_sha256 if decision else None,
        "proposal_structure_completeness": decision.structure_completeness if decision else None,
    }


def _backrecord(structure_id: str, status: str, decision: Any, review_image_path: str | Path | None) -> dict[str, Any]:
    return {"structure_id": structure_id, "review_status": status, "checks": decision.checks if decision else None, "stereo_unresolved": decision.stereo_unresolved if decision else False, "notes": decision.notes if decision else None, "review_image_path": str(review_image_path) if review_image_path else None}


def _apply_backrender(base: dict[str, Any], decision: Any) -> str:
    if decision is None:
        base["backrender_review_status"] = "HUMAN_REVIEW_REQUIRED"
        return "HUMAN_REVIEW_REQUIRED"
    if decision.stereo_unresolved:
        base["backrender_review_status"] = "STEREO_UNRESOLVED"
        return "STEREO_UNRESOLVED"
    checks = decision.checks
    required_true = [key for key in checks if key != "unexplained_difference"]
    passed = all(checks[key] for key in required_true) and checks.get("unexplained_difference") is False and not decision.needs_human_review
    base["backrender_review_status"] = "BACKRENDER_REVIEW_PASS" if passed else "BACKRENDER_REVIEW_FAILED"
    return base["backrender_review_status"]


def _queue(base: dict[str, Any], reason: str, package: dict[str, Any]) -> dict[str, Any]:
    crop_status = package.get("crop_qc", {}).get("status") if isinstance(package.get("crop_qc"), dict) else None
    if reason.startswith("AI_VISION_"):
        actions = ["AI_PROPOSED_CANDIDATE", "EVIDENCE_INSUFFICIENT"]
    elif reason == "CROP_GATE_REVIEW":
        actions = ["SELECT_EXISTING_CROP", "RESEGMENT_LOCAL_ROI", "MERGE_SEGMENTS", "SPLIT_SEGMENT", "MASK_NONSTRUCTURE", "VALID_MULTICOMPONENT", "GENERIC_SCAFFOLD", "OPEN_FRAGMENT", "EVIDENCE_INSUFFICIENT"]
    else:
        actions = ["SELECT_A", "SELECT_B", "BOTH_EQUIVALENT", "NEITHER_MATCHES", "EVIDENCE_INSUFFICIENT"]
    return {"structure_id": base["structure_id"], "segment_id": base["segment_id"], "reason": reason, "crop_status": crop_status, "candidate_a_id": base["candidate_a_id"], "candidate_b_id": base["candidate_b_id"], "allowed_actions": actions, "review_package": package, "release_to_final": False}


def _provenance(structure_id: str, segment: dict[str, Any] | None, refs: list[str], notes: str) -> list[dict[str, Any]]:
    return [{"evidence_id": f"arbitration-{sha256_value({'structure_id': structure_id, 'refs': refs})[:16]}", "producer": "structure_arbitration", "source_type": "OCSR_CANDIDATE_AND_CROP_EVIDENCE", "source_ref": structure_id, "source_hash": None, "page": segment.get("page_number") if isinstance(segment, dict) and isinstance(segment.get("page_number"), int) else None, "bbox": segment.get("bbox_page") if isinstance(segment, dict) and isinstance(segment.get("bbox_page"), list) else None, "field_paths": ["data.resolved_structures"], "notes": notes}]


def _safe(value: str) -> str:
    return "".join(char if char.isalnum() or char in {"-", "_"} else "_" for char in value)


def _validate_rows(rows: list[dict[str, Any]], schema: dict[str, Any], label: str) -> None:
    for index, row in enumerate(rows):
        errors = list(Draft202012Validator(schema).iter_errors(row))
        if errors:
            raise ValueError(f"{label}[{index}] does not satisfy its schema: {errors[0].message}")
