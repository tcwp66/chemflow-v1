from __future__ import annotations

import json
import copy
from pathlib import Path

from PIL import Image, ImageDraw

from chem_workflow.modules.visual_reviewer import (
    FileVisualReviewExporter,
    FileVisualReviewImporter,
    ImportedFileVisualReviewer,
    JsonCommandRdkitStructureRenderer,
    VisualStructureReviewer,
    VisualStructureReviewSettings,
)
from chem_workflow.modules.visual_reviewer.adapters import VisualReviewerResult
from chem_workflow.orchestration.run_context import RunContext
from chem_workflow.io import load_json
from chem_workflow.schemas.common import validate_artifact
from chem_workflow.schemas.visual_structure_review import DEPICTION_EQUIVALENCE_SCHEMA, VISUAL_REVIEW_VALIDATION_SCHEMA
from chem_workflow.statuses.common import ModuleStatus


class _StaticReviewer:
    def __init__(self, review: dict | None = None, *, status: str = "SUCCESS") -> None:
        self.review_payload = review
        self.status = status
        self.bundles: list[dict] = []

    def provenance_config(self) -> dict[str, object]:
        return {"kind": "test-static-reviewer", "status": self.status}

    def review(self, bundle: dict) -> VisualReviewerResult:
        self.bundles.append(bundle)
        if self.status != "SUCCESS":
            return VisualReviewerResult(self.status, None, "TEST_REVIEWER_STATUS", "Test reviewer intentionally withheld a decision.")
        review = copy.deepcopy(self.review_payload)
        if isinstance(review, dict):
            # A compliant reviewer must compare every topology-critical anchor
            # before claiming a connectivity pass.  The static test double
            # represents that complete observation without changing the
            # behavioural assertions of individual mismatch tests.
            topology = bundle.get("topology_reference") if isinstance(bundle.get("topology_reference"), dict) else {}
            anchors = topology.get("anchors") if isinstance(topology.get("anchors"), list) else []
            comparisons = review.get("anchor_comparisons") if isinstance(review.get("anchor_comparisons"), list) else []
            seen = {row.get("anchor_id") for row in comparisons if isinstance(row, dict)}
            for anchor in anchors:
                if not isinstance(anchor, dict) or not isinstance(anchor.get("anchor_id"), str) or anchor["anchor_id"] in seen:
                    continue
                comparisons.append(
                    {
                        "anchor_id": anchor["anchor_id"],
                        "source_region": [1, 1, 100, 100],
                        "render_region": [1, 1, 100, 100],
                        "local_relationship_description": "the source and render retain the same local ring, substituent, atom, or bond attachment relationship",
                        "comparison_status": "MATCH",
                        "confidence": 0.94,
                    }
                )
            review["anchor_comparisons"] = comparisons
            semantic = bundle.get("semantic_evidence") if isinstance(bundle.get("semantic_evidence"), list) else []
            if semantic and not review.get("semantic_evidence_assessments"):
                review["semantic_evidence_assessments"] = [
                    {
                        "evidence_id": item["evidence_id"],
                        "status": "CONSISTENT_WITH_RENDER",
                        "source_text_observation": "The labelled source record was reviewed as a structural cross-check.",
                        "comparison_rationale": "The source image and rendered graph show no contradiction with the labelled evidence record.",
                        "confidence": 0.94,
                    }
                    for item in semantic
                    if isinstance(item, dict) and isinstance(item.get("evidence_id"), str)
                ]
            review["prompt_version"] = str(bundle.get("bundle_version") or review.get("prompt_version") or "")
        return VisualReviewerResult("SUCCESS", review, None, None)


def _pass_review(*, stereo: bool | None = None, stereo_status: str | None = None) -> dict:
    reviewed_stereo_status = stereo_status or ("STEREO_VISUAL_PASS" if stereo is True else "STEREO_NOT_APPLICABLE")
    geometry_observations: list[dict] = []
    if reviewed_stereo_status == "STEREO_VISUAL_PASS":
        geometry_observations = [
            {
                "anchor_id": "anchor:stereo:1",
                "status": "CONFIRMED",
                "geometry_type": "WEDGE_HASH",
                "source_region": [30, 20, 70, 100],
                "render_region": [40, 30, 90, 120],
                "source_mark": "SOLID_WEDGE",
                "render_mark": "HASHED_WEDGE",
                "configuration_relation": "SAME_CONFIGURATION",
                "local_relationship_description": "the wedge bond is attached to the same stereogenic center and local substituent environments in both depictions",
                "confidence": 0.94,
            }
        ]
    elif reviewed_stereo_status in {"STEREO_MISMATCH", "MIRROR_DEPICTION_STEREO_RISK"}:
        geometry_observations = [
            {
                "anchor_id": "anchor:stereo:1",
                "status": "MISMATCH",
                "geometry_type": "WEDGE_HASH",
                "source_region": [30, 20, 70, 100],
                "render_region": [40, 30, 90, 120],
                "source_mark": "SOLID_WEDGE",
                "render_mark": "HASHED_WEDGE",
                "configuration_relation": "OPPOSITE_CONFIGURATION",
                "local_relationship_description": "the wedge bond has an opposite local stereochemical relationship at the same attachment environment",
                "confidence": 0.94,
            }
        ]
    return {
        "source_aromaticity_observations": [],
        "source_anchor_observations": [
            {"anchor_id": "anchor:component:1", "source_region": [1, 1, 100, 100], "observed_feature": "whole molecular component and its local bond network", "confidence": 0.94}
        ],
        "stereo_geometry_observations": geometry_observations,
        "semantic_evidence_assessments": [],
        "connectivity_review_status": "CONNECTIVITY_VISUAL_PASS",
        "stereo_review_status": reviewed_stereo_status,
        "depiction_equivalence_status": "DEPICTION_EQUIVALENT",
        "mismatch_categories": [],
        "anchor_comparisons": [
            {"anchor_id": "anchor:component:1", "source_region": [1, 1, 100, 100], "render_region": [1, 1, 100, 100], "local_relationship_description": "the component preserves the same local atom and bond connectivity", "comparison_status": "MATCH", "confidence": 0.94}
        ],
        "subgraph_equivalence": {"subgraph_equivalence_status": "NOT_APPLICABLE", "exchangeable_subgraph_pairs": [], "non_equivalent_subgraph_conflicts": []},
        "mismatch_evidence": [],
        "missing_in_render": [],
        "extra_in_render": [],
        "unexplained_differences": [],
        "confidence": 0.94,
        "reviewer_model": "independent-test-vlm",
        "prompt_version": "visual-review-v6-semantic-structural-audit",
    }


def _make_image(path: Path, text: str) -> None:
    image = Image.new("RGB", (420, 260), "white")
    draw = ImageDraw.Draw(image)
    draw.line((60, 130, 360, 130), fill="black", width=3)
    draw.text((20, 20), text, fill="black")
    image.save(path)


def _write_inputs(tmp_path: Path, *, canonical: str = "CCO", role: str = "reactant", stereo_status: str = "STEREO_NOT_APPLICABLE", release_stereo: bool = True, definitions: list[dict] | None = None, selection_source: str = "DUAL_OCSR") -> dict[str, Path]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    figure = tmp_path / "figure.png"
    structure = tmp_path / "structure.png"
    context = tmp_path / "context.png"
    _make_image(figure, "Figure source")
    _make_image(structure, "Structure crop")
    _make_image(context, "Context crop")
    validated = {
        "document_id": "paper",
        "validated_structures": [
            {
                "structure_id": "structure-1",
                "segment_id": "segment-1",
                "compound_label": "2a",
                "canonical_smiles_isomeric": canonical,
                "release_connectivity": True,
                "release_stereo": release_stereo,
                "release_to_graph": True,
                "stereo_status": stereo_status,
                "component_type": "SINGLE_COMPONENT",
                "formal_charge": 0,
                "fragment_count": 1,
                "evidence_refs": ["validated-evidence"],
            }
        ],
    }
    resolved = {
        "document_id": "paper",
        "structures": [
            {
                "structure_id": "structure-1",
                "segment_id": "segment-1",
                "reaction_role": role,
                "selection_source": selection_source,
                "selected_smiles": canonical,
                "decision_reasons": ["This must not enter blind bundle"],
                "candidate_a_id": "molscribe-secret",
            }
        ],
    }
    segments = {
        "document_id": "paper",
        "figures": [{"figure_id": "figure-1", "image_path": str(figure)}],
        "segments": [
            {
                "segment_id": "segment-1",
                "figure_id": "figure-1",
                "page_number": 2,
                "reaction_role": role,
                "context_crop_path": str(context),
                "structure_crop_path": str(structure),
                "bbox_figure": [10, 10, 100, 100],
                "classifier_hints": [],
            }
        ],
    }
    crop_qc = {"document_id": "paper", "crops": [{"segment_id": "segment-1", "selected_crop_path": str(structure)}]}
    symbols = {"document_id": "paper", "definitions": definitions or []}
    paths = {
        "validated": tmp_path / "validated_structures.json",
        "resolved": tmp_path / "resolved_structures.json",
        "segments": tmp_path / "structure_segments.json",
        "crop_qc": tmp_path / "crop_qc.json",
        "symbols": tmp_path / "symbol_definitions.json",
    }
    for name, value in (("validated", validated), ("resolved", resolved), ("segments", segments), ("crop_qc", crop_qc), ("symbols", symbols)):
        paths[name].write_text(json.dumps(value), encoding="utf-8")
    return paths


def _renderer() -> JsonCommandRdkitStructureRenderer:
    root = Path(__file__).resolve().parents[2]
    return JsonCommandRdkitStructureRenderer((r"D:\ai4s\rdkit-demo-env\python.exe", str(root / "tools" / "local_rdkit_visual_render_runner.py")), timeout_seconds=60)


def _run(tmp_path: Path, default_config, paths: dict[str, Path], reviewer, *, programmatic_connectivity_audit: bool = False, ai_vision_abbreviation_registry_path: Path | None = None, paper_evidence_index_path: Path | None = None) -> object:
    return VisualStructureReviewer(
        VisualStructureReviewSettings(
            validated_structures_path=paths["validated"],
            resolved_structures_path=paths["resolved"],
            structure_segments_path=paths["segments"],
            crop_qc_path=paths["crop_qc"],
            paper_evidence_index_path=paper_evidence_index_path,
            symbol_definitions_path=paths["symbols"],
            programmatic_connectivity_audit=programmatic_connectivity_audit,
            ai_vision_abbreviation_registry_path=ai_vision_abbreviation_registry_path,
        ),
        renderer=_renderer(),
        reviewer=reviewer,
    ).run(context=RunContext("visual-review", tmp_path / "run", default_config), dependencies={}, input_fingerprint="fixture")


def test_blinded_visual_pass_renders_and_releases_nonstereo_structure(tmp_path, default_config) -> None:
    reviewer = _StaticReviewer(_pass_review())
    result = _run(tmp_path, default_config, _write_inputs(tmp_path), reviewer)
    assert result.status is ModuleStatus.SUCCESS
    row = result.artifact["data"]["reviews"][0]
    assert row["review_status"] == "VISUAL_REVIEW_PASS"
    assert row["release_to_graph"] is True
    assert row["release_status"] == "RELEASED"
    assert Path(row["rendered_structure_path"]).is_file()
    validation_sidecar = load_json(Path(result.artifact["data"]["outputs"]["visual_review_validation"]))
    depiction_sidecar = load_json(Path(result.artifact["data"]["outputs"]["depiction_equivalence_report"]))
    validate_artifact(validation_sidecar, VISUAL_REVIEW_VALIDATION_SCHEMA)
    validate_artifact(depiction_sidecar, DEPICTION_EQUIVALENCE_SCHEMA)
    assert validation_sidecar["data"]["validations"][0]["validation_status"] == "VALID"
    assert depiction_sidecar["data"]["depictions"][0]["connectivity_review_status"] == "CONNECTIVITY_VISUAL_PASS"
    bundle = reviewer.bundles[0]
    bundle_text = json.dumps(bundle)
    assert "selection_source" not in bundle_text
    assert "decision_reasons" not in bundle_text
    assert "candidate_a_id" not in bundle_text
    assert "OCSR" not in bundle_text
    assert "selected_candidate_id" not in bundle_text


def test_blind_bundle_includes_only_label_bound_paper_and_si_semantic_evidence(tmp_path, default_config) -> None:
    paths = _write_inputs(tmp_path)
    index = tmp_path / "paper_evidence_index.json"
    index.write_text(
        json.dumps(
            {
                "document_id": "paper",
                "evidence_records": [
                    {
                        "evidence_id": "si:2a",
                        "evidence_type": "SI_SYNTHESIS_RECORD",
                        "document_role": "SI",
                        "page": 17,
                        "bbox": [10, 20, 100, 60],
                        "text_span": "Compound 2a: ethyl 5-(2,4-dimethoxyphenyl)-5-oxopentanoate.",
                        "compound_labels": ["2a"],
                        "reaction_labels": ["reaction-1"],
                        "confidence": 1.0,
                        "content_hash": "a" * 64,
                    },
                    {
                        "evidence_id": "si:other",
                        "evidence_type": "SI_SYNTHESIS_RECORD",
                        "document_role": "SI",
                        "page": 18,
                        "bbox": None,
                        "text_span": "Compound 2b must not be supplied to the 2a audit.",
                        "compound_labels": ["2b"],
                        "reaction_labels": [],
                        "confidence": 1.0,
                        "content_hash": "b" * 64,
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    reviewer = _StaticReviewer(_pass_review())
    result = _run(tmp_path, default_config, paths, reviewer, paper_evidence_index_path=index)

    assert result.status is ModuleStatus.SUCCESS
    bundle = reviewer.bundles[0]
    assert bundle["semantic_evidence"] == [
        {
            "evidence_id": "si:2a",
            "evidence_type": "SI_SYNTHESIS_RECORD",
            "document_role": "SI",
            "page": 17,
            "bbox": [10, 20, 100, 60],
            "text": "Compound 2a: ethyl 5-(2,4-dimethoxyphenyl)-5-oxopentanoate.",
            "text_sha256": "a" * 64,
            "compound_labels": ["2a"],
            "reaction_labels": ["reaction-1"],
            "confidence": 1.0,
        }
    ]
    assert result.artifact["data"]["source_paper_evidence_index_path"] == str(index.resolve())
    assert any(item["source_type"] == "LABEL_BOUND_PAPER_SEMANTIC_EVIDENCE" for item in result.artifact["provenance"])


def test_semantic_contradiction_cannot_be_silently_released(tmp_path, default_config) -> None:
    paths = _write_inputs(tmp_path)
    index = tmp_path / "paper_evidence_index.json"
    index.write_text(
        json.dumps(
            {
                "document_id": "paper",
                "evidence_records": [
                    {
                        "evidence_id": "si:2a",
                        "evidence_type": "SI_SYNTHESIS_RECORD",
                        "document_role": "SI",
                        "page": 17,
                        "bbox": None,
                        "text_span": "Compound 2a: ethyl 5-(2,4-dimethoxyphenyl)-5-oxopentanoate.",
                        "compound_labels": ["2a"],
                        "reaction_labels": [],
                        "confidence": 1.0,
                        "content_hash": "a" * 64,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    review = _pass_review()
    review["semantic_evidence_assessments"] = [
        {
            "evidence_id": "si:2a",
            "status": "CONTRADICTION_WITH_RENDER",
            "source_text_observation": "The SI name specifies a five-carbon dicarbonyl chain.",
            "comparison_rationale": "The source/render comparison shows a different chain continuation.",
            "confidence": 0.97,
        }
    ]
    result = _run(tmp_path, default_config, paths, _StaticReviewer(review), paper_evidence_index_path=index)

    row = result.artifact["data"]["reviews"][0]
    assert row["release_to_graph"] is False
    assert row["review_status"] == "REVIEWER_INVALID_OUTPUT"
    assert "SEMANTIC_CONTRADICTION_CANNOT_CONNECTIVITY_PASS" in row["visual_review_validation_issues"]


def test_ai_proposed_multicomponent_candidate_gets_only_redacted_fixed_abbreviation_reference(tmp_path, default_config) -> None:
    paths = _write_inputs(
        tmp_path,
        canonical="c1ccccc1[I+]c1ccccc1.[B-](F)(F)(F)F",
        selection_source="AI_PROPOSED",
    )
    registry = tmp_path / "ai_vision_abbreviations.json"
    registry.write_text(
        json.dumps(
            {
                "registry_id": "fixed-visible-abbreviations",
                "registry_version": "1.0.0",
                "allowed_abbreviations": [
                    {
                        "canonical_abbreviation": "Ph",
                        "display_variants": ["Ph"],
                        "kind": "ATTACHED_FRAGMENT",
                        "expansion_smiles": "[*:1]c1ccccc1",
                        "visual_expansion_description": "phenyl group: a six-membered aromatic ring attached through one ring carbon",
                    },
                    {
                        "canonical_abbreviation": "BF4",
                        "display_variants": ["BF4"],
                        "kind": "DISCRETE_COUNTERION",
                        "expansion_smiles": "[B-](F)(F)(F)F",
                        "visual_expansion_description": "tetrafluoroborate counterion: one boron centre with four fluorine atoms",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    review = _pass_review()
    review["source_aromaticity_observations"] = [
        {
            "ring_id": "source:Ph_display_1",
            "visible_double_bond_count": None,
            "double_bond_position_evidence": ["The source uses the visible controlled abbreviation Ph rather than drawing individual ring bonds."],
            "aromaticity_observation": "AROMATIC",
            "aromaticity_evidence_kind": "CONTROLLED_ABBREVIATION_REFERENCE",
            "evidence": ["Visible source label Ph is exactly listed in the supplied controlled reference as a phenyl group."],
        }
    ]
    reviewer = _StaticReviewer(review)
    result = _run(
        tmp_path,
        default_config,
        paths,
        reviewer,
        ai_vision_abbreviation_registry_path=registry,
    )

    assert result.status is ModuleStatus.SUCCESS
    bundle = reviewer.bundles[0]
    reference = bundle["visible_abbreviation_reference"]
    assert reference["registry_id"] == "fixed-visible-abbreviations"
    assert {row["canonical_abbreviation"] for row in reference["allowed_display_abbreviations"]} == {"Ph", "BF4"}
    blind_text = json.dumps(bundle)
    assert "expansion_smiles" not in blind_text
    assert "c1ccccc1[I+]" not in blind_text
    assert any("fixed visual expansion" in instruction for instruction in bundle["candidate_comparison_task"]["instructions"])
    assert result.artifact["data"]["reviews"][0]["review_status"] == "VISUAL_REVIEW_PASS"
    assert result.artifact["data"]["reviews"][0]["ocsr_release_status"] == "AI_VISION_RDKIT_VISUAL_PASS"


def test_programmatic_depiction_pass_skips_external_reviewer_only_for_low_risk_structure(tmp_path, default_config) -> None:
    paths = _write_inputs(tmp_path, canonical="CCO")
    rendered = _renderer().render("CCO")
    assert rendered.status == "SUCCESS" and rendered.png_bytes is not None
    structure_path = Path(json.loads(paths["segments"].read_text(encoding="utf-8"))["segments"][0]["structure_crop_path"])
    structure_path.write_bytes(rendered.png_bytes)
    result = VisualStructureReviewer(
        VisualStructureReviewSettings(
            validated_structures_path=paths["validated"],
            resolved_structures_path=paths["resolved"],
            structure_segments_path=paths["segments"],
            crop_qc_path=paths["crop_qc"],
            symbol_definitions_path=paths["symbols"],
        ),
        renderer=_renderer(),
    ).run(context=RunContext("programmatic-review", tmp_path / "run", default_config), dependencies={}, input_fingerprint="fixture")
    row = result.artifact["data"]["reviews"][0]
    assert row["programmatic_connectivity_audit"]["status"] == "PROGRAMMATIC_VISUAL_PASS"
    assert row["reviewer_model"] == "programmatic-depiction-audit-1.1.1"
    assert row["review_status"] == "VISUAL_REVIEW_PASS"
    assert row["release_to_graph"] is True


def test_ring_topology_never_skips_independent_visual_audit(tmp_path, default_config) -> None:
    paths = _write_inputs(tmp_path, canonical="c1ccccc1")
    rendered = _renderer().render("c1ccccc1")
    assert rendered.status == "SUCCESS" and rendered.png_bytes is not None
    structure_path = Path(json.loads(paths["segments"].read_text(encoding="utf-8"))["segments"][0]["structure_crop_path"])
    structure_path.write_bytes(rendered.png_bytes)
    result = VisualStructureReviewer(
        VisualStructureReviewSettings(
            validated_structures_path=paths["validated"],
            resolved_structures_path=paths["resolved"],
            structure_segments_path=paths["segments"],
            crop_qc_path=paths["crop_qc"],
            symbol_definitions_path=paths["symbols"],
        ),
        renderer=_renderer(),
    ).run(context=RunContext("programmatic-review-ring", tmp_path / "ring-run", default_config), dependencies={}, input_fingerprint="fixture")
    row = result.artifact["data"]["reviews"][0]
    assert row["programmatic_connectivity_audit"]["status"] == "PROGRAMMATIC_VISUAL_PASS"
    assert row["programmatic_connectivity_audit"]["independent_structural_audit_required"] is True
    assert "RING_TOPOLOGY" in row["programmatic_connectivity_audit"]["independent_structural_audit_reasons"]
    assert row["review_status"] == "REVIEWER_NOT_CONFIGURED"
    assert row["release_to_graph"] is False


def test_chiral_structure_visual_gate_uses_rdkit_marking_not_upstream_stereo_release(tmp_path, default_config) -> None:
    reviewer = _StaticReviewer(_pass_review(stereo=True))
    paths = _write_inputs(tmp_path, canonical="F[C@H](Cl)Br", stereo_status="STEREO_VALID", release_stereo=False)
    result = _run(tmp_path, default_config, paths, reviewer)
    row = result.artifact["data"]["reviews"][0]
    assert result.status is ModuleStatus.SUCCESS
    assert row["review_status"] == "VISUAL_REVIEW_PASS"
    assert row["visual_stereo_pass"] is True
    assert row["rdkit_stereo_status"] == "RDKIT_STEREO_PASS"
    assert row["release_to_graph"] is True


def test_blind_bundle_does_not_require_stereo_without_rdkit_stereo_anchor(tmp_path, default_config) -> None:
    reviewer = _StaticReviewer(_pass_review())
    paths = _write_inputs(tmp_path, canonical="CCO", stereo_status="STEREO_UNRESOLVED")

    result = _run(tmp_path, default_config, paths, reviewer)

    # The upstream unresolved stereo state remains fail-closed; this assertion
    # only verifies that the blind-review contract itself is not impossible.
    assert result.status is ModuleStatus.REVIEW_REQUIRED
    assert reviewer.bundles[0]["validation_summary"]["stereo_present"] is False
    assert not any(
        anchor["anchor_type"] == "STEREO_CENTER_OR_BOND"
        for anchor in reviewer.bundles[0]["topology_reference"]["anchors"]
    )


def test_primary_visual_pass_is_program_released_only_after_blinded_review(tmp_path, default_config) -> None:
    result = _run(tmp_path, default_config, _write_inputs(tmp_path, selection_source="MOLSCRIBE_PRIMARY"), _StaticReviewer(_pass_review()))
    row = result.artifact["data"]["reviews"][0]
    assert row["visual_outcome"] == "VISUAL_EXACT_MATCH"
    assert row["ocsr_release_status"] == "SINGLE_OCSR_VISUAL_PASS"
    assert row["release_to_graph"] is True


def test_molscribe_only_policy_can_release_only_after_rdkit_backrender_review_passes(tmp_path, default_config) -> None:
    paths = _write_inputs(tmp_path, selection_source="MOLSCRIBE_PRIMARY")
    payload = json.loads(paths["resolved"].read_text(encoding="utf-8"))
    payload["structures"][0].update({"secondary_escalation_required": True, "secondary_escalation_reasons": ["PRIMARY_OUTPUT_SYMBOL_OR_STEREO_RISK"], "secondary_model_status": "SECONDARY_MODEL_DISABLED_BY_POLICY"})
    paths["resolved"].write_text(json.dumps(payload), encoding="utf-8")
    result = _run(tmp_path, default_config, paths, _StaticReviewer(_pass_review()))
    row = result.artifact["data"]["reviews"][0]
    assert result.status is ModuleStatus.SUCCESS
    assert row["review_status"] == "VISUAL_REVIEW_PASS"
    assert row["secondary_model_status"] == "DISABLED_BY_POLICY"
    assert row["ocsr_release_status"] == "SINGLE_OCSR_VISUAL_PASS"
    assert row["release_to_graph"] is True


def test_orientation_changed_depiction_is_not_a_connectivity_failure(tmp_path, default_config) -> None:
    review = _pass_review()
    review["depiction_equivalence_status"] = "DEPICTION_ORIENTATION_CHANGED"
    result = _run(tmp_path, default_config, _write_inputs(tmp_path), _StaticReviewer(review))
    row = result.artifact["data"]["reviews"][0]
    assert result.status is ModuleStatus.SUCCESS
    assert row["connectivity_review_status"] == "CONNECTIVITY_VISUAL_PASS"
    assert row["depiction_equivalence_status"] == "DEPICTION_ORIENTATION_CHANGED"
    assert row["review_status"] == "VISUAL_REVIEW_PASS"
    assert row["release_to_graph"] is True


def test_orientation_only_mismatch_is_rejected_then_fails_safe(tmp_path, default_config) -> None:
    review = _pass_review()
    review.update(
        {
            "connectivity_review_status": "SUBSTITUENT_ATTACHMENT_MISMATCH",
            "mismatch_categories": ["SUBSTITUENT_ATTACHMENT_MISMATCH"],
            "mismatch_evidence": [
                {"mismatch_type": "SUBSTITUENT_ATTACHMENT_MISMATCH", "source_region": [1, 1, 100, 100], "render_region": [1, 1, 100, 100], "compared_anchor_ids": ["anchor:component:1"], "local_relationship_description": "the substituent is on the left", "confidence": 0.9}
            ],
            "anchor_comparisons": [
                {"anchor_id": "anchor:component:1", "source_region": [1, 1, 100, 100], "render_region": [1, 1, 100, 100], "local_relationship_description": "the component is drawn on the right", "comparison_status": "MISMATCH", "confidence": 0.9}
            ],
        }
    )
    reviewer = _StaticReviewer(review)
    result = _run(tmp_path, default_config, _write_inputs(tmp_path), reviewer)
    row = result.artifact["data"]["reviews"][0]
    assert len(reviewer.bundles) == 2
    assert row["orientation_retry_count"] == 1
    assert row["orientation_retry_status"] == "RETRY_EVIDENCE_INSUFFICIENT"
    assert Path(str(row["orientation_retry_bundle_path"])).is_file()
    assert isinstance(row["orientation_retry_task_sha256"], str) and len(row["orientation_retry_task_sha256"]) == 64
    assert isinstance(row["visual_review_queue_sha256"], str) and len(row["visual_review_queue_sha256"]) == 64
    assert row["visual_review_validation_status"] == "EVIDENCE_INSUFFICIENT"
    assert row["connectivity_review_status"] == "CONNECTIVITY_EVIDENCE_INSUFFICIENT"
    assert row["release_to_graph"] is False


def test_chiral_mirror_risk_is_stereo_only_and_never_releases_stereo(tmp_path, default_config) -> None:
    review = _pass_review(stereo=False, stereo_status="MIRROR_DEPICTION_STEREO_RISK")
    review.update(
        {
            "mismatch_categories": ["STEREO_MISMATCH"],
            "mismatch_evidence": [
                {"mismatch_type": "STEREO_MISMATCH", "source_region": [1, 1, 100, 100], "render_region": [1, 1, 100, 100], "compared_anchor_ids": ["anchor:component:1"], "local_relationship_description": "the wedge bond at the stereochemical attachment has opposite handedness", "confidence": 0.92}
            ],
            "anchor_comparisons": [
                {"anchor_id": "anchor:component:1", "source_region": [1, 1, 100, 100], "render_region": [1, 1, 100, 100], "local_relationship_description": "connectivity is unchanged at the stereochemical center", "comparison_status": "MATCH", "confidence": 0.92}
            ],
        }
    )
    result = _run(tmp_path, default_config, _write_inputs(tmp_path, canonical="F[C@H](Cl)Br", stereo_status="STEREO_VALID", release_stereo=True), _StaticReviewer(review))
    row = result.artifact["data"]["reviews"][0]
    assert row["connectivity_review_status"] == "CONNECTIVITY_VISUAL_PASS"
    assert row["stereo_review_status"] == "MIRROR_DEPICTION_STEREO_RISK"
    assert row["release_to_graph"] is False


def test_primary_visual_mismatch_requests_secondary_but_never_rewrites_smiles(tmp_path, default_config) -> None:
    mismatch = _pass_review()
    mismatch.update(
        {
            "connectivity_review_status": "SUBSTITUENT_ATTACHMENT_MISMATCH",
            "mismatch_categories": ["SUBSTITUENT_ATTACHMENT_MISMATCH"],
            "mismatch_evidence": [
                {"mismatch_type": "SUBSTITUENT_ATTACHMENT_MISMATCH", "source_region": [1, 1, 100, 100], "render_region": [1, 1, 100, 100], "compared_anchor_ids": ["anchor:component:1"], "local_relationship_description": "a substituent is attached to a topologically different ring atom", "confidence": 0.94}
            ],
            "anchor_comparisons": [
                {"anchor_id": "anchor:component:1", "source_region": [1, 1, 100, 100], "render_region": [1, 1, 100, 100], "local_relationship_description": "the substituent attachment environment differs at the component anchor", "comparison_status": "MISMATCH", "confidence": 0.94}
            ],
            "unexplained_differences": ["SUBSTITUENT_ATTACHMENT_MISMATCH"],
        }
    )
    result = _run(tmp_path, default_config, _write_inputs(tmp_path, selection_source="MOLSCRIBE_PRIMARY"), _StaticReviewer(mismatch))
    row = result.artifact["data"]["reviews"][0]
    assert row["review_status"] == "VISUAL_REVIEW_FAIL"
    assert row["ocsr_release_status"] == "SECONDARY_MODEL_REQUIRED"
    assert row["secondary_escalation_required"] is True
    assert row["release_to_graph"] is False


def test_aromatic_benzene_plus_nonaromatic_bromocyclohexadiene_is_connectivity_pass_but_stereo_blocked(tmp_path, default_config) -> None:
    """Regression: two six-membered rings do not imply two aromatic rings."""
    fixture_path = Path(__file__).resolve().parents[1] / "fixtures" / "visual_review" / "guan_scheme1_2a_aromaticity_regression.json"
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    review = _pass_review(stereo=None, stereo_status="STEREO_UNRESOLVED")
    review.update(
        {
            "source_aromaticity_observations": fixture["source_aromaticity_observations"],
        }
    )
    paths = _write_inputs(
        tmp_path,
        canonical="Cc1ccc([C@H](O)C2=C(Br)CCC=C2)cc1",
        stereo_status="STEREO_VALID",
        release_stereo=False,
        selection_source="MOLSCRIBE_PRIMARY",
    )
    payload = json.loads(paths["resolved"].read_text(encoding="utf-8"))
    payload["structures"][0]["secondary_model_status"] = "SECONDARY_MODEL_UNAVAILABLE"
    paths["resolved"].write_text(json.dumps(payload), encoding="utf-8")
    result = _run(tmp_path, default_config, paths, _StaticReviewer(review))
    row = result.artifact["data"]["reviews"][0]
    assert row["rdkit_audit_summary"]["aromatic_ring_count"] == fixture["expected_rdkit_audit"]["aromatic_ring_count"]
    assert row["visual_skeleton_status"] == fixture["expected_result"]["visual_connectivity_status"]
    assert row["visual_bond_orders_status"] == fixture["expected_result"]["visual_connectivity_status"]
    assert row["visual_aromaticity_status"] == fixture["expected_result"]["visual_aromaticity_status"]
    assert row["visual_stereo_status"] == fixture["expected_result"]["visual_stereo_status"]
    assert row["review_status"] == "VISUAL_CONNECTIVITY_PASS"
    assert row["secondary_model_requirement"] == fixture["expected_result"]["secondary_model_requirement"]
    assert row["secondary_model_status"] == fixture["expected_result"]["secondary_model_status"]
    assert row["release_status"] == fixture["expected_result"]["release_status"]
    assert row["release_to_graph"] is fixture["expected_result"]["release_to_graph"]


def test_rdkit_audit_summary_counts_two_aromatic_rings() -> None:
    result = _renderer().render("c1ccccc1-c2ccccc2")
    assert result.status == "SUCCESS"
    assert result.audit_summary is not None
    assert result.audit_summary["ring_count"] == 2
    assert result.audit_summary["aromatic_ring_count"] == 2
    assert all(ring["is_aromatic"] is True for ring in result.audit_summary["rings"])


def test_aromaticity_unresolved_is_not_a_structure_mismatch(tmp_path, default_config) -> None:
    review = _pass_review()
    review.update(
        {
            "connectivity_review_status": "CONNECTIVITY_EVIDENCE_INSUFFICIENT",
            "source_aromaticity_observations": [
                {"ring_id": "source_ring_1", "visible_double_bond_count": None, "double_bond_position_evidence": [], "aromaticity_observation": "AROMATICITY_UNRESOLVED", "evidence": ["double bonds obscured in source crop"]}
            ],
        }
    )
    result = _run(tmp_path, default_config, _write_inputs(tmp_path, canonical="c1ccccc1", selection_source="MOLSCRIBE_PRIMARY"), _StaticReviewer(review))
    row = result.artifact["data"]["reviews"][0]
    assert row["review_status"] == "VISUAL_AROMATICITY_UNRESOLVED"
    assert row["visual_aromaticity_status"] == "AROMATICITY_UNRESOLVED"
    assert row["secondary_model_requirement"] == "REQUIRED"
    assert row["release_to_graph"] is False


def test_programmatic_connectivity_audit_reduces_reviewer_retry_without_releasing(tmp_path, default_config) -> None:
    review = _pass_review()
    review.update(
        {
            "connectivity_review_status": "CONNECTIVITY_EVIDENCE_INSUFFICIENT",
            "source_aromaticity_observations": [
                {"ring_id": "source_ring_1", "visible_double_bond_count": None, "double_bond_position_evidence": [], "aromaticity_observation": "AROMATICITY_UNRESOLVED", "evidence": ["reviewer did not resolve bond orders"]}
            ],
            "depiction_equivalence_status": "DEPICTION_COMPARISON_UNRESOLVED",
            "anchor_comparisons": [
                {"anchor_id": "anchor:component:1", "source_region": [1, 1, 100, 100], "render_region": [1, 1, 100, 100], "local_relationship_description": "no source-to-render connectivity conclusion was recorded", "comparison_status": "UNRESOLVED", "confidence": 0.0}
            ],
        }
    )
    paths = _write_inputs(tmp_path, canonical="c1ccccc1", selection_source="MOLSCRIBE_PRIMARY")
    crop_qc = json.loads(paths["crop_qc"].read_text(encoding="utf-8"))
    crop_qc["crops"][0]["release_to_ocsr"] = True
    paths["crop_qc"].write_text(json.dumps(crop_qc), encoding="utf-8")
    result = _run(tmp_path, default_config, paths, _StaticReviewer(review), programmatic_connectivity_audit=True)
    row = result.artifact["data"]["reviews"][0]
    assert row["review_status"] == "PROGRAMMATIC_CONNECTIVITY_AUDITED"
    assert row["programmatic_connectivity_audit"]["status"] == "PROGRAMMATIC_CONNECTIVITY_AUDITED"
    assert row["programmatic_connectivity_audit"]["source_image_comparison"] == "NOT_PERFORMED"
    assert row["release_to_graph"] is False


def test_candidate_with_erroneous_aromatic_ring_is_bond_order_mismatch(tmp_path, default_config) -> None:
    review = _pass_review()
    review.update(
        {
            "connectivity_review_status": "BOND_ORDER_MISMATCH",
            "mismatch_categories": ["BOND_ORDER_MISMATCH"],
            "mismatch_evidence": [
                {"mismatch_type": "BOND_ORDER_MISMATCH", "source_region": [1, 1, 100, 100], "render_region": [1, 1, 100, 100], "compared_anchor_ids": ["anchor:component:1"], "local_relationship_description": "the ring bond-order pattern is not the same graph relationship", "confidence": 0.94}
            ],
            "anchor_comparisons": [
                {"anchor_id": "anchor:component:1", "source_region": [1, 1, 100, 100], "render_region": [1, 1, 100, 100], "local_relationship_description": "the component contains a non-equivalent bond order at the ring anchor", "comparison_status": "MISMATCH", "confidence": 0.94}
            ],
            "source_aromaticity_observations": [
                {"ring_id": "source_ring_1", "visible_double_bond_count": 2, "double_bond_position_evidence": ["upper-left", "lower-right"], "aromaticity_observation": "NON_AROMATIC", "evidence": ["only two visible double bonds"]}
            ],
            "unexplained_differences": ["CANDIDATE_AROMATICIZED_NONAROMATIC_RING"],
        }
    )
    result = _run(tmp_path, default_config, _write_inputs(tmp_path, canonical="c1ccccc1", selection_source="MOLSCRIBE_PRIMARY"), _StaticReviewer(review))
    row = result.artifact["data"]["reviews"][0]
    assert row["review_status"] == "VISUAL_BOND_ORDER_MISMATCH"
    assert row["visual_aromaticity_status"] == "MISMATCH"
    assert row["ocsr_release_status"] == "SECONDARY_MODEL_REQUIRED"
    assert row["release_to_graph"] is False


def test_symbol_conflict_and_reviewer_scope_violation_cannot_release(tmp_path, default_config) -> None:
    blocked_definition = [{"segment_id": "segment-1", "symbol": "Ar", "role": "R_GROUP_PLACEHOLDER", "status": "DEFINITION_NOT_FOUND"}]
    reviewer = _StaticReviewer(_pass_review())
    result = _run(tmp_path, default_config, _write_inputs(tmp_path, definitions=blocked_definition), reviewer)
    row = result.artifact["data"]["reviews"][0]
    assert row["review_status"] == "HUMAN_REVIEW_REQUIRED"
    assert row["release_to_graph"] is False
    assert reviewer.bundles == []

    scope_reviewer = _StaticReviewer(status="SCOPE_VIOLATION")
    result = _run(tmp_path, default_config, _write_inputs(tmp_path / "scope"), scope_reviewer)
    row = result.artifact["data"]["reviews"][0]
    assert row["review_status"] == "REVIEWER_SCOPE_VIOLATION"
    assert row["release_to_graph"] is False


def test_unconfigured_independent_reviewer_is_an_explicit_nonrelease(tmp_path, default_config) -> None:
    paths = _write_inputs(tmp_path)
    result = VisualStructureReviewer(
        VisualStructureReviewSettings(
            validated_structures_path=paths["validated"],
            resolved_structures_path=paths["resolved"],
            structure_segments_path=paths["segments"],
            crop_qc_path=paths["crop_qc"],
            symbol_definitions_path=paths["symbols"],
        ),
        renderer=_renderer(),
    ).run(context=RunContext("no-reviewer", tmp_path / "run", default_config), dependencies={}, input_fingerprint="fixture")
    row = result.artifact["data"]["reviews"][0]
    assert result.status is ModuleStatus.REVIEW_REQUIRED
    assert row["review_status"] == "REVIEWER_NOT_CONFIGURED"
    assert row["release_to_graph"] is False


def test_accepted_file_review_replays_only_visual_checks_before_deterministic_release(tmp_path, default_config) -> None:
    paths = _write_inputs(tmp_path)
    first_reviewer = _StaticReviewer(_pass_review())
    first = _run(tmp_path, default_config, paths, first_reviewer)
    bundle_path = Path(first.artifact["data"]["reviews"][0]["review_bundle_path"])
    exported = FileVisualReviewExporter().export(bundle_path=bundle_path, package_root=tmp_path / "exchange")
    request = json.loads(Path(exported["request_path"]).read_text(encoding="utf-8"))
    response = {
        "protocol": "chem_workflow.file_visual_review",
        "protocol_version": "1.3.0",
        "request_id": request["request_id"],
        "bundle_sha256": request["bundle_sha256"],
        "image_hashes": request["image_hashes"],
        "reviewer_id": "external-codex-reviewer",
        "reviewed_at": "2026-07-18T08:00:00+00:00",
        "review": _pass_review(),
    }
    response["review"]["anchor_comparisons"].append(
        {
            "anchor_id": "anchor:unique-element:O",
            "source_region": [1, 1, 100, 100],
            "render_region": [1, 1, 100, 100],
            "local_relationship_description": "the unique oxygen atom retains the same local atom and bond attachment environment",
            "comparison_status": "MATCH",
            "confidence": 0.94,
        }
    )
    response_path = tmp_path / "response.json"
    response_path.write_text(json.dumps(response), encoding="utf-8")
    receipt_path = tmp_path / "receipt.json"
    FileVisualReviewImporter().import_response(
        package_dir=Path(exported["package_dir"]),
        response_path=response_path,
        receipt_path=receipt_path,
        registry_path=tmp_path / "registry.json",
    )

    replay = _run(tmp_path, default_config, paths, ImportedFileVisualReviewer(receipt_path))
    row = replay.artifact["data"]["reviews"][0]
    assert replay.status is ModuleStatus.SUCCESS
    assert row["review_status"] == "VISUAL_REVIEW_PASS"
    assert row["release_to_graph"] is True
    assert replay.artifact["data"]["reviewer_backend"]["kind"] == "file_visual_review_receipt"
