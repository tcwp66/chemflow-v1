from __future__ import annotations

import json
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from chem_workflow.modules.structure_resolver.arbitration import ArbitrationSettings, StructureCandidateArbitrator
from chem_workflow.modules.structure_resolver.rdkit_adapter import JsonCommandRdkitComparator
from chem_workflow.modules.structure_resolver.review import JsonDecisionFileBackrenderProvider, JsonDecisionFileReviewProvider
from chem_workflow.io import sha256_file
from chem_workflow.orchestration.run_context import RunContext
from chem_workflow.statuses.common import ModuleStatus


def _candidate(candidate_id: str, model: str, smiles: str) -> dict:
    return {"candidate_id": candidate_id, "model_name": model, "preprocess_variant": "RGB", "raw_smiles": smiles, "status": "SUCCESS", "provenance_id": f"e-{candidate_id}"}


def _write_inputs(tmp_path: Path, rows: list[dict]) -> tuple[Path, Path, Path, Path, Path]:
    image_path = tmp_path / "crop.png"
    image = Image.new("RGB", (120, 80), "white")
    ImageDraw.Draw(image).line((12, 40, 108, 40), fill="black", width=3)
    image.save(image_path)
    figure_path = tmp_path / "figure.png"
    image.save(figure_path)
    crops, segments, targets = [], [], []
    for row in rows:
        sid = row["segment_id"]
        crops.append({"segment_id": sid, "release_to_ocsr": row.get("release", True), "status": "CROP_PASS" if row.get("release", True) else "SEGMENT_CONTAMINATED", "selected_crop_path": str(image_path) if row.get("release", True) else None, "provenance_ids": [f"qc-{sid}"]})
        segments.append({"segment_id": sid, "figure_id": "fig-1", "figure_object_id": f"obj-{sid}", "reaction_id": "r1", "reaction_role": "reactant", "compound_label": sid, "page_number": 1, "bbox_page": [1, 1, 2, 2], "structure_crop_path": str(image_path), "bbox_crop_path": str(image_path), "context_crop_path": str(image_path), "provenance_ids": [f"seg-{sid}"]})
        targets.append({"segment_id": sid, "candidates": row.get("candidates", []), "provenance_ids": [f"ocsr-{sid}"], **row.get("target_extra", {})})
    paths = {
        "crop": tmp_path / "crop_qc.json",
        "segments": tmp_path / "structure_segments.json",
        "ocsr": tmp_path / "ocsr_candidates.json",
        "topology": tmp_path / "reaction_topology.json",
        "mapping": tmp_path / "multimodal_mapping.json",
    }
    paths["crop"].write_text(json.dumps({"document_id": "paper", "crops": crops}), encoding="utf-8")
    paths["segments"].write_text(json.dumps({"document_id": "paper", "segments": segments}), encoding="utf-8")
    paths["ocsr"].write_text(json.dumps({"document_id": "paper", "targets": targets}), encoding="utf-8")
    paths["topology"].write_text(json.dumps({"document_id": "paper", "figures": [{"figure_id": "fig-1", "image_path": str(figure_path)}]}), encoding="utf-8")
    paths["mapping"].write_text(json.dumps({"document_id": "paper", "mappings": []}), encoding="utf-8")
    return paths["crop"], paths["segments"], paths["ocsr"], paths["topology"], paths["mapping"]


def _runner() -> JsonCommandRdkitComparator:
    root = Path(__file__).resolve().parents[2]
    return JsonCommandRdkitComparator((r"D:\ai4s\rdkit-demo-env\python.exe", str(root / "tools" / "local_rdkit_review_runner.py")))


def _run(tmp_path: Path, default_config, rows: list[dict], *, ai_path: Path | None = None, back_path: Path | None = None, symbol_path: Path | None = None, symbol_observation_path: Path | None = None, audit_existing_ocsr_candidates: bool = False, allow_ai_vision_candidate_recovery: bool = False, allow_ai_vision_repair_after_visual_mismatch: bool = False):
    crop, segments, ocsr, topology, mapping = _write_inputs(tmp_path, rows)
    return StructureCandidateArbitrator(
        ArbitrationSettings(crop, segments, ocsr, topology, mapping, symbol_definitions_path=symbol_path, symbol_observations_path=symbol_observation_path, audit_existing_ocsr_candidates=audit_existing_ocsr_candidates, allow_ai_vision_candidate_recovery=allow_ai_vision_candidate_recovery, allow_ai_vision_repair_after_visual_mismatch=allow_ai_vision_repair_after_visual_mismatch),
        rdkit_comparator=_runner(),
        ai_reviewer=JsonDecisionFileReviewProvider(ai_path) if ai_path else None,
        backrender_reviewer=JsonDecisionFileBackrenderProvider(back_path) if back_path else None,
    ).run(context=RunContext("arbitration", tmp_path / "run", default_config), dependencies={}, input_fingerprint="fixture")


@pytest.mark.parametrize(
    ("name", "left", "right", "expected", "candidate_graph_status", "release"),
    [
        ("identical", "CCO", "CCO", "DUAL_OCSR_EXACT_PASS", "DUAL_CANDIDATE_GRAPH_AGREEMENT", True),
        ("isomorphic", "CCO", "OCC", "DUAL_OCSR_ISOMORPHIC_PASS", "DUAL_CANDIDATE_GRAPH_AGREEMENT", True),
        ("stereo", "F[C@H](Cl)Br", "F[C@@H](Cl)Br", "STEREO_CONFLICT", "DUAL_CANDIDATE_CONNECTIVITY_AGREEMENT_STEREO_CONFLICT", False),
        ("single-valid", "CCO", "not-a-smiles", "SINGLE_VALID_CANDIDATE", "SINGLE_CANDIDATE_AVAILABLE", False),
        ("lead-anomaly", "[Pb]", "c1ccccc1", "DUAL_OCSR_CONFLICT", "DUAL_CANDIDATE_GRAPH_CONFLICT", False),
        ("different", "CCO", "CCN", "DUAL_OCSR_CONFLICT", "DUAL_CANDIDATE_GRAPH_CONFLICT", False),
    ],
)
def test_rdkit_candidate_decision_matrix(tmp_path, default_config, name, left, right, expected, candidate_graph_status, release) -> None:
    result = _run(tmp_path, default_config, [{"segment_id": name, "candidates": [_candidate(f"{name}-m", "MolScribe", left), _candidate(f"{name}-d", "DECIMER_IMAGE_TRANSFORMER", right)]}])
    record = result.artifact["data"]["resolved_structures"][0]
    assert record["comparison_status"] == expected
    assert record["candidate_graph_status"] == candidate_graph_status
    assert record["release_to_final"] is release
    if release:
        assert record["selection_source"] == "DUAL_OCSR"
        assert record["canonical_smiles"] is not None
        comparison = json.loads(Path(result.artifact["data"]["outputs"]["structure_arbitration"]).read_text(encoding="utf-8"))["comparisons"][0]
        assert len(comparison["backrender_paths"]) == 2
        assert all(Path(path).is_file() for path in comparison["backrender_paths"].values())
        assert Path(comparison["review_image_path"]).is_file()
    else:
        assert record["human_review_status"] == "HUMAN_REVIEW_REQUIRED"


def test_crop_gate_enters_non_bypass_review_queue(tmp_path, default_config) -> None:
    result = _run(tmp_path, default_config, [{"segment_id": "gated", "release": False, "candidates": [_candidate("gated-m", "MolScribe", "CCO"), _candidate("gated-d", "DECIMER_IMAGE_TRANSFORMER", "CCO")]}])
    record = result.artifact["data"]["resolved_structures"][0]
    assert result.status is ModuleStatus.REVIEW_REQUIRED
    assert record["comparison_status"] == "CROP_GATE_REVIEW"
    assert record["release_to_final"] is False
    queue = json.loads(Path(result.artifact["data"]["outputs"]["review_queue"]).read_text(encoding="utf-8"))["queue"]
    assert queue[0]["reason"] == "CROP_GATE_REVIEW"
    assert "RESEGMENT_LOCAL_ROI" in queue[0]["allowed_actions"]


def test_ai_selection_requires_second_review_and_is_non_releasing(tmp_path, default_config) -> None:
    ai_path = tmp_path / "ai.json"
    back_path = tmp_path / "back.json"
    ai_path.write_text(json.dumps({"reviews": [{"structure_id": "structure:ai", "action": "SELECT_A", "confidence": 0.8, "visible_evidence": ["ring visible"], "mismatch_locations": [], "needs_second_review": True, "needs_human_review": False}]}), encoding="utf-8")
    checks = {key: True for key in ["scaffold_match", "ring_system_match", "atom_elements_match", "substituent_identity_match", "substituent_position_match", "bond_order_match", "charge_match", "component_count_match", "stereo_match", "abbreviation_match"]}
    checks["unexplained_difference"] = False
    back_path.write_text(json.dumps({"reviews": [{"structure_id": "structure:ai", "checks": checks, "stereo_unresolved": False, "needs_human_review": False}]}), encoding="utf-8")
    result = _run(tmp_path, default_config, [{"segment_id": "ai", "candidates": [_candidate("ai-m", "MolScribe", "CCO"), _candidate("ai-d", "DECIMER_IMAGE_TRANSFORMER", "CCN")]}], ai_path=ai_path, back_path=back_path)
    record = result.artifact["data"]["resolved_structures"][0]
    assert record["ai_review_status"] == "AI_SELECTED_A"
    assert record["backrender_review_status"] == "BACKRENDER_REVIEW_PASS"
    assert record["selection_source"] == "AI_SELECTED"
    assert record["release_to_final"] is False
    assert record["human_review_status"] == "HUMAN_REVIEW_REQUIRED"


def test_symbol_evidence_blocks_ocsr_wildcard_repair_and_is_visible_to_review(tmp_path, default_config) -> None:
    symbol_path = tmp_path / "symbol_definitions.json"
    symbol_path.write_text(
        json.dumps(
            {
                "document_id": "paper",
                "definitions": [
                    {
                        "segment_id": "symbol-conflict",
                        "role": "STEREOCENTER_MARKER",
                        "status": "RESOLVED",
                        "ocsr_wildcard_detected": True,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    result = _run(
        tmp_path,
        default_config,
        [{"segment_id": "symbol-conflict", "candidates": [_candidate("symbol-m", "MolScribe", "[*]C"), _candidate("symbol-d", "DECIMER_IMAGE_TRANSFORMER", "[*]C")]}],
        symbol_path=symbol_path,
    )
    record = result.artifact["data"]["resolved_structures"][0]
    assert result.status is ModuleStatus.REVIEW_REQUIRED
    assert record["comparison_status"] == "REVIEW_REQUIRED"
    assert record["release_to_final"] is False
    assert "OCSR_WILDCARD_CONFLICTS_STEREOCENTER_MARKER" in record["decision_reasons"]
    queue = json.loads(Path(result.artifact["data"]["outputs"]["review_queue"]).read_text(encoding="utf-8"))["queue"]
    assert queue[0]["review_package"]["symbol_definitions"][0]["role"] == "STEREOCENTER_MARKER"


def test_raw_symbol_observations_are_directly_consumed_and_block_automatic_release(tmp_path, default_config) -> None:
    observations_path = tmp_path / "symbol_observations.json"
    observations_path.write_text(
        json.dumps(
            {
                "document_id": "paper",
                "observations": [
                    {
                        "observation_id": "visual-ar-1",
                        "segment_id": "visual-ar",
                        "symbol_text": "Ar",
                        "geometry_status": "OPEN_CONNECTION_SYMBOL",
                        "source_image_path": "fixture://context.png",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    result = _run(
        tmp_path,
        default_config,
        [{"segment_id": "visual-ar", "candidates": [_candidate("visual-ar-m", "MolScribe", "CCO"), _candidate("visual-ar-d", "DECIMER_IMAGE_TRANSFORMER", "CCO")]}],
        symbol_observation_path=observations_path,
    )
    record = result.artifact["data"]["resolved_structures"][0]
    assert result.status is ModuleStatus.REVIEW_REQUIRED
    assert record["comparison_status"] == "REVIEW_REQUIRED"
    assert record["release_to_final"] is False
    assert "OPEN_CONNECTION_SYMBOL_REQUIRES_TEXT_DEFINITION" in record["decision_reasons"]
    queue = json.loads(Path(result.artifact["data"]["outputs"]["review_queue"]).read_text(encoding="utf-8"))["queue"]
    assert queue[0]["review_package"]["symbol_observations"][0]["observation_id"] == "visual-ar-1"


def test_valid_molscribe_primary_is_selected_only_for_rdkit_and_visual_gate(tmp_path, default_config) -> None:
    result = _run(tmp_path, default_config, [{"segment_id": "primary", "candidates": [_candidate("primary-m", "MolScribe", "CCO")]}])
    record = result.artifact["data"]["resolved_structures"][0]
    assert result.status is ModuleStatus.SUCCESS
    assert record["comparison_status"] == "SINGLE_PRIMARY_RDKIT_PARSE_PASS"
    assert record["candidate_graph_status"] == "SINGLE_CANDIDATE_AVAILABLE"
    assert record["selection_source"] == "MOLSCRIBE_PRIMARY"
    assert record["selected_smiles"] == "CCO"
    assert record["release_to_final"] is False


def test_codex_can_reject_an_existing_single_molscribe_candidate_without_repairing_it(tmp_path, default_config) -> None:
    ai_path = tmp_path / "codex-reject.json"
    ai_path.write_text(
        json.dumps(
            {
                "reviews": [
                    {
                        "structure_id": "structure:primary-audit",
                        "action": "NEITHER_MATCHES",
                        "confidence": 0.99,
                        "visible_evidence": ["source ring aromaticity differs"],
                        "mismatch_locations": ["left ring"],
                        "needs_second_review": False,
                        "needs_human_review": False,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    result = _run(
        tmp_path,
        default_config,
        [{"segment_id": "primary-audit", "candidates": [_candidate("primary-audit-m", "MolScribe", "CCO")]}],
        ai_path=ai_path,
        audit_existing_ocsr_candidates=True,
    )
    record = result.artifact["data"]["resolved_structures"][0]
    assert result.status is ModuleStatus.REVIEW_REQUIRED
    assert record["comparison_status"] == "SINGLE_PRIMARY_RDKIT_PARSE_PASS"
    assert record["ai_review_status"] == "AI_NEITHER_MATCHES"
    assert record["selected_candidate_id"] is None
    assert record["selected_smiles"] is None
    assert record["selection_source"] == "NONE"
    assert record["release_to_final"] is False
    assert "AI_AUDIT_REJECTED_ARCHIVED_CANDIDATE" in record["decision_reasons"]


def test_user_authorized_codex_repair_after_documented_molscribe_visual_mismatch(tmp_path, default_config) -> None:
    crop, segments, ocsr, topology, mapping = _write_inputs(
        tmp_path,
        [{"segment_id": "primary-repair", "candidates": [_candidate("primary-repair-m", "MolScribe", "CCN")]}],
    )
    source_hash = sha256_file(tmp_path / "crop.png")
    decision_path = tmp_path / "codex-repair.json"
    decision_path.write_text(
        json.dumps(
            {
                "reviews": [
                    {
                        "structure_id": "structure:primary-repair",
                        "action": "AI_PROPOSED_CANDIDATE",
                        "proposed_smiles": "CCO",
                        "source_image_sha256": source_hash,
                        "structure_completeness": "CLOSED_STRUCTURE_CONFIRMED",
                        "confidence": 0.93,
                        "visible_evidence": ["source crop shows an oxygen-bearing terminal group"],
                        "mismatch_locations": ["MolScribe candidate contains nitrogen where the source crop has oxygen"],
                        "needs_second_review": True,
                        "needs_human_review": False,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    result = StructureCandidateArbitrator(
        ArbitrationSettings(
            crop,
            segments,
            ocsr,
            topology,
            mapping,
            ai_vision_proposals_path=decision_path,
            allow_ai_vision_candidate_recovery=True,
            audit_existing_ocsr_candidates=True,
            allow_ai_vision_repair_after_visual_mismatch=True,
        ),
        rdkit_comparator=_runner(),
        ai_reviewer=JsonDecisionFileReviewProvider(decision_path),
    ).run(context=RunContext("primary-repair", tmp_path / "run", default_config), dependencies={}, input_fingerprint="fixture")
    record = result.artifact["data"]["resolved_structures"][0]
    assert result.status is ModuleStatus.SUCCESS
    assert record["comparison_status"] == "AI_VISION_RDKIT_PARSE_PASS"
    assert record["selection_source"] == "AI_PROPOSED"
    assert record["selected_smiles"] == "CCO"
    assert record["release_to_final"] is False
    assert "MOLSCRIBE_VISUAL_MISMATCH_REPAIR_CANDIDATE" in record["decision_reasons"]
    audit = json.loads(Path(result.artifact["data"]["outputs"]["ai_structure_review"]).read_text(encoding="utf-8"))["reviews"][0]
    assert audit["mismatch_locations"] == ["MolScribe candidate contains nitrogen where the source crop has oxygen"]


def test_visual_mismatch_repair_requires_source_local_mismatch_evidence(tmp_path, default_config) -> None:
    crop, segments, ocsr, topology, mapping = _write_inputs(
        tmp_path,
        [{"segment_id": "repair-without-evidence", "candidates": [_candidate("repair-without-evidence-m", "MolScribe", "CCN")]}],
    )
    source_hash = sha256_file(tmp_path / "crop.png")
    decision_path = tmp_path / "repair-without-evidence.json"
    decision_path.write_text(
        json.dumps(
            {
                "reviews": [
                    {
                        "structure_id": "structure:repair-without-evidence",
                        "action": "AI_PROPOSED_CANDIDATE",
                        "proposed_smiles": "CCO",
                        "source_image_sha256": source_hash,
                        "structure_completeness": "CLOSED_STRUCTURE_CONFIRMED",
                        "confidence": 0.93,
                        "visible_evidence": [],
                        "mismatch_locations": [],
                        "needs_second_review": True,
                        "needs_human_review": False,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    result = StructureCandidateArbitrator(
        ArbitrationSettings(
            crop,
            segments,
            ocsr,
            topology,
            mapping,
            ai_vision_proposals_path=decision_path,
            allow_ai_vision_candidate_recovery=True,
            audit_existing_ocsr_candidates=True,
            allow_ai_vision_repair_after_visual_mismatch=True,
        ),
        rdkit_comparator=_runner(),
        ai_reviewer=JsonDecisionFileReviewProvider(decision_path),
    ).run(context=RunContext("repair-without-evidence", tmp_path / "run", default_config), dependencies={}, input_fingerprint="fixture")
    record = result.artifact["data"]["resolved_structures"][0]
    assert result.status is ModuleStatus.REVIEW_REQUIRED
    assert record["selected_smiles"] is None
    assert "AI_REPAIR_REQUIRES_VISIBLE_MISMATCH_EVIDENCE" in record["decision_reasons"]


def test_unparseable_primary_requires_secondary_or_human_review(tmp_path, default_config) -> None:
    result = _run(tmp_path, default_config, [{"segment_id": "bad-primary", "candidates": [_candidate("bad-primary-m", "MolScribe", "not-a-smiles")]}])
    record = result.artifact["data"]["resolved_structures"][0]
    assert result.status is ModuleStatus.REVIEW_REQUIRED
    assert record["comparison_status"] == "SECONDARY_MODEL_REQUIRED"
    assert record["secondary_escalation_required"] is True
    assert record["release_to_final"] is False


def test_unavailable_triggered_secondary_is_explicitly_routed_to_human_review(tmp_path, default_config) -> None:
    result = _run(tmp_path, default_config, [{"segment_id": "secondary-missing", "candidates": [_candidate("secondary-missing-m", "MolScribe", "[Pb]")], "target_extra": {"secondary_model_status": "SECONDARY_MODEL_UNAVAILABLE"}}])
    record = result.artifact["data"]["resolved_structures"][0]
    assert record["comparison_status"] == "SECONDARY_MODEL_REQUIRED"
    assert record["secondary_model_status"] == "SECONDARY_MODEL_UNAVAILABLE"
    assert "SECONDARY_MODEL_UNAVAILABLE" in record["secondary_escalation_reasons"]


def test_molscribe_only_risk_continues_to_rdkit_and_visual_gate(tmp_path, default_config) -> None:
    result = _run(
        tmp_path,
        default_config,
        [{"segment_id": "policy-disabled", "candidates": [_candidate("policy-disabled-m", "MolScribe", "CCO")], "target_extra": {"secondary_escalation_required": True, "secondary_escalation_reasons": ["MOLSCRIBE_LOW_CONFIDENCE"], "secondary_model_status": "SECONDARY_MODEL_DISABLED_BY_POLICY"}}],
    )
    record = result.artifact["data"]["resolved_structures"][0]
    assert result.status is ModuleStatus.SUCCESS
    assert record["comparison_status"] == "SINGLE_PRIMARY_RDKIT_PARSE_PASS"
    assert record["selection_source"] == "MOLSCRIBE_PRIMARY"
    assert record["secondary_model_status"] == "SECONDARY_MODEL_DISABLED_BY_POLICY"
    assert record["human_review_status"] == "NOT_REVIEWED"
    assert record["release_to_final"] is False


def test_molscribe_wildcard_is_nonreleasing_but_reaches_visual_gate(tmp_path, default_config) -> None:
    """A disabled secondary model must not suppress source-vs-backrender evidence."""
    result = _run(
        tmp_path,
        default_config,
        [{"segment_id": "wildcard", "candidates": [_candidate("wildcard-m", "MolScribe", "[*]CO")], "target_extra": {"secondary_escalation_required": True, "secondary_escalation_reasons": ["WILDCARD_ATOM_PRESENT"], "secondary_model_status": "SECONDARY_MODEL_DISABLED_BY_POLICY"}}],
    )
    record = result.artifact["data"]["resolved_structures"][0]
    assert result.status is ModuleStatus.SUCCESS
    assert record["comparison_status"] == "SINGLE_PRIMARY_RDKIT_PARSE_PASS"
    assert record["selection_source"] == "MOLSCRIBE_PRIMARY"
    assert record["selected_smiles"] == "[*]CO"
    assert record["connectivity_pass"] is False
    assert "WILDCARD_ATOM_PRESENT" in record["decision_reasons"]
    assert record["release_to_final"] is False


def test_source_bound_ai_vision_candidate_recovers_only_ocsr_open_fragment(tmp_path, default_config) -> None:
    crop, segments, ocsr, topology, mapping = _write_inputs(
        tmp_path,
        [{"segment_id": "vision", "candidates": [_candidate("vision-m", "MolScribe", "[*]CO")] }],
    )
    source_hash = sha256_file(tmp_path / "crop.png")
    decision_path = tmp_path / "ai-proposal.json"
    decision_path.write_text(
        json.dumps(
            {
                "reviews": [
                    {
                        "structure_id": "structure:vision",
                        "action": "AI_PROPOSED_CANDIDATE",
                        "proposed_smiles": "CCO",
                        "source_image_sha256": source_hash,
                        "structure_completeness": "CLOSED_STRUCTURE_CONFIRMED",
                        "confidence": 0.92,
                        "visible_evidence": ["closed three-atom chain"],
                        "mismatch_locations": [],
                        "needs_second_review": True,
                        "needs_human_review": False,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    result = StructureCandidateArbitrator(
        ArbitrationSettings(
            crop,
            segments,
            ocsr,
            topology,
            mapping,
            ai_vision_proposals_path=decision_path,
            allow_ai_vision_candidate_recovery=True,
        ),
        rdkit_comparator=_runner(),
        ai_reviewer=JsonDecisionFileReviewProvider(decision_path),
    ).run(context=RunContext("ai-vision-recovery", tmp_path / "run", default_config), dependencies={}, input_fingerprint="fixture")
    record = result.artifact["data"]["resolved_structures"][0]
    assert result.status is ModuleStatus.SUCCESS
    assert record["comparison_status"] == "AI_VISION_RDKIT_PARSE_PASS"
    assert record["selection_source"] == "AI_PROPOSED"
    assert record["selected_smiles"] == "CCO"
    assert record["release_to_final"] is False
    assert record["human_review_status"] == "NOT_REVIEWED"
    assert "INDEPENDENT_VISUAL_AND_STEREO_REVIEW_REQUIRED" in record["decision_reasons"]
    audit = json.loads(Path(result.artifact["data"]["outputs"]["ai_structure_review"]).read_text(encoding="utf-8"))["reviews"][0]
    assert audit["proposal_source_image_sha256"] == source_hash
    assert audit["proposal_raw_smiles_sha256"]


def test_scope_markush_wildcard_is_archived_without_ai_graph_generation(tmp_path, default_config) -> None:
    crop, segments, ocsr, topology, mapping = _write_inputs(
        tmp_path,
        [{"segment_id": "scope-markush", "candidates": [_candidate("scope-markush-m", "MolScribe", "[*]CO")]}],
    )
    scene_path = tmp_path / "reaction_scene.json"
    scene_path.write_text(
        json.dumps(
            {
                "document_id": "paper",
                "figures": [
                    {
                        "figure_id": "fig-1",
                        "scene_kind": "SCOPE_SCENE",
                        "selection_status": "SELECTED_FOR_SEGMENTATION",
                        "ocsr_eligible": True,
                        "ai_recovery_eligible": True,
                        "selected_structure_object_ids": ["obj-scope-markush"],
                        "evidence_refs": ["scope-caption"],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    result = StructureCandidateArbitrator(
        ArbitrationSettings(
            crop,
            segments,
            ocsr,
            topology,
            mapping,
            reaction_scene_path=scene_path,
            allow_ai_vision_candidate_recovery=True,
        ),
        rdkit_comparator=_runner(),
    ).run(context=RunContext("scope-markush", tmp_path / "run", default_config), dependencies={}, input_fingerprint="fixture")
    record = result.artifact["data"]["resolved_structures"][0]
    assert result.status is ModuleStatus.SUCCESS
    assert record["selection_source"] == "NONE"
    assert record["selected_smiles"] is None
    assert record["release_to_final"] is False
    assert "SCOPE_TEMPLATE_PARTIAL_NONDEFINITE" in record["decision_reasons"]
    queue = json.loads(Path(result.artifact["data"]["outputs"]["review_queue"]).read_text(encoding="utf-8"))["queue"]
    assert queue == []


def test_ai_vision_request_carries_only_hashed_fixed_abbreviations(tmp_path, default_config) -> None:
    crop, segments, ocsr, topology, mapping = _write_inputs(
        tmp_path,
        [{"segment_id": "abbreviation", "candidates": [_candidate("abbr-m", "MolScribe", "[*]CO")]}],
    )
    registry_path = tmp_path / "ai-vision-abbreviations.json"
    registry_path.write_text(
        json.dumps(
            {
                "registry_id": "test-fixed-display-abbreviations",
                "registry_version": "1.0.0",
                "allowed_abbreviations": [
                    {
                        "canonical_abbreviation": "Ph",
                        "display_variants": ["Ph"],
                        "kind": "ATTACHED_FRAGMENT",
                        "expansion_smiles": "[*:1]c1ccccc1",
                        "visual_expansion_description": "phenyl group",
                        "expansion_policy": "FIXED_VISIBLE_ABBREVIATION_ONLY",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    result = StructureCandidateArbitrator(
        ArbitrationSettings(
            crop,
            segments,
            ocsr,
            topology,
            mapping,
            ai_vision_abbreviation_registry_path=registry_path,
            allow_ai_vision_candidate_recovery=True,
        ),
        rdkit_comparator=_runner(),
    ).run(context=RunContext("ai-vision-abbreviation-registry", tmp_path / "run", default_config), dependencies={}, input_fingerprint="fixture")
    assert result.status is ModuleStatus.REVIEW_REQUIRED
    assert result.artifact["data"]["source_ai_vision_abbreviation_registry_sha256"] == sha256_file(registry_path)
    assert result.artifact["data"]["resolved_structures"][0]["ai_review_status"] == "AI_AUDIT_REQUESTED"
    request_manifest = json.loads(Path(result.artifact["data"]["outputs"]["ai_vision_proposal_requests"]).read_text(encoding="utf-8"))
    assert request_manifest["requests"][0]["structure_id"] == "structure:abbreviation"
    queue = json.loads(Path(result.artifact["data"]["outputs"]["review_queue"]).read_text(encoding="utf-8"))["queue"]
    registry = queue[0]["review_package"]["allowed_abbreviation_registry"]
    assert registry["registry_id"] == "test-fixed-display-abbreviations"
    assert registry["allowed_abbreviation_expansions"] == [
        {
            "canonical_abbreviation": "Ph",
            "display_variants": ["Ph"],
            "kind": "ATTACHED_FRAGMENT",
            "expansion_smiles": "[*:1]c1ccccc1",
            "visual_expansion_description": "phenyl group",
            "expansion_policy": "FIXED_VISIBLE_ABBREVIATION_ONLY",
        }
    ]
