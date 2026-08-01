from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path

import pytest

from chem_workflow.io import sha256_file, sha256_value
from chem_workflow.modules.event_role_identity import build_event_role_identity
from chem_workflow.modules.structure_state_machine.preflight import (
    PREFLIGHT_CONTRACT,
    preflight_reviewer_requests,
    validate_dispatch_manifest_entry,
)


def _write(path: Path, value: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    return path


def _request(source: Path, render: Path) -> dict:
    checks = {
        "rdkit_chemistry": "PASS",
        "formula_hrms": "NOT_EVALUATED",
        "name_scaffold_substitution": "PASS",
        "abbreviations": "PASS",
        "reaction_continuity": "PASS",
        "protecting_group_lifecycle": "NOT_EVALUATED",
        "stereochemistry": "NOT_EVALUATED",
        "cross_page_identity": "NOT_EVALUATED",
    }
    return {
        "request_contract": "chem_workflow.ai_universal_structure_reviewer_request/v2",
        "structure_id": "structure:1",
        "segment_id": "segment:1",
        "source_crop": str(source.resolve()),
        "source_crop_sha256": sha256_file(source),
        "candidate_smiles": "CCO",
        "rdkit_render": str(render.resolve()),
        "rdkit_render_sha256": sha256_file(render),
        "compound_label": "2a",
        "systematic_name": None,
        "formula_hrms": None,
        "reaction_context": {},
        "stereo_evidence": {},
        "cross_page_evidence": {},
        "context_evidence_refs": [],
        "objective_checks": checks,
        "required_semantic_checks": [
            "formula_hrms",
            "name_scaffold_substitution",
            "protecting_group_lifecycle",
            "stereochemistry",
            "cross_page_identity",
        ],
        "required_audit_dimensions": [
            "scaffold",
            "ring_connectivity",
            "functional_groups_and_bond_orders",
            "substituents_and_positions",
            "elements_abbreviations_protecting_groups",
            "reaction_pairing",
            "bond_changes_atom_sources_reaction_type",
            "condition_roles",
            "stereochemistry",
            "stereo_lifecycle",
        ],
        "blindness": {
            "candidate_origin_withheld": True,
            "generator_reasoning_withheld": True,
            "confidence_withheld": True,
            "candidate_ranking_withheld": True,
            "repair_history_withheld": True,
            "release_state_withheld": True,
        },
        "allowed_decisions": ["PASS", "REPAIR", "REJECT", "INSUFFICIENT_EVIDENCE"],
        "repair_policy": {
            "repaired_smiles_allowed": True,
            "repaired_smiles_requires_full_revalidation": True,
            "max_local_repairs": 2,
        },
        "release_authority": "NONE",
    }


def _v3_request(source: Path, render: Path) -> dict:
    request = _request(source, render)
    request["request_contract"] = "chem_workflow.ai_universal_structure_reviewer_request/v3"
    request["program_preflight_checks"] = request.pop("objective_checks")
    request["objective_facts"] = {
        "structure_delta": {
            "computed_features": {"molecular_formula": "C2H6O", "ring_size_multiset": []},
            "text_constraints": [{"constraint_type": "MOLECULAR_FORMULA", "expected_value": "C2H6O"}],
            "comparisons": {"formula": {"expected": ["C2H6O"], "actual": "C2H6O"}},
        },
        "reaction_mapping": {"mapped_atom_ratio": 1.0, "formed_bonds": []},
    }
    return request


@pytest.fixture
def ascii_staging_root() -> Path:
    root = Path(tempfile.mkdtemp(prefix="chemflow-reviewer-preflight-")).resolve()
    if not str(root).isascii():
        shutil.rmtree(root)
        pytest.skip("No ASCII-safe system temporary directory is available.")
    yield root
    shutil.rmtree(root, ignore_errors=True)


def test_preflight_stages_unicode_source_paths_under_ascii_hash_paths(
    tmp_path: Path,
    ascii_staging_root: Path,
) -> None:
    evidence_dir = tmp_path / "中文证据"
    evidence_dir.mkdir()
    source = evidence_dir / "源图.png"
    render = evidence_dir / "回绘.png"
    source.write_bytes(b"source-image")
    render.write_bytes(b"render-image")
    request = _request(source, render)
    request_dir = tmp_path / "请求"
    _write(request_dir / "结构.json", request)
    manifest_path = tmp_path / "dispatch-manifest.json"

    manifest = preflight_reviewer_requests(
        request_dir=request_dir,
        staging_root=ascii_staging_root,
        output_manifest=manifest_path,
    )

    assert manifest["contract"] == PREFLIGHT_CONTRACT
    assert manifest["dispatch_ready_count"] == 1
    assert manifest["blocked_count"] == 0
    entry = manifest["entries"][0]
    dispatch_path = Path(entry["dispatch_request_path"])
    dispatch = json.loads(dispatch_path.read_text(encoding="utf-8"))
    assert str(dispatch_path).isascii()
    assert dispatch["source_crop"].isascii()
    assert dispatch["rdkit_render"].isascii()
    assert sha256_file(Path(dispatch["source_crop"])) == request["source_crop_sha256"]
    assert sha256_file(Path(dispatch["rdkit_render"])) == request["rdkit_render_sha256"]
    assert entry["canonical_request_sha256"] == sha256_value(request)
    assert entry["dispatch_request_sha256"] == sha256_value(dispatch)


def test_v3_dispatch_strips_program_verdicts_but_keeps_objective_facts(
    tmp_path: Path,
    ascii_staging_root: Path,
) -> None:
    source = tmp_path / "source-v3.png"
    render = tmp_path / "render-v3.png"
    source.write_bytes(b"source-v3")
    render.write_bytes(b"render-v3")
    request = _v3_request(source, render)
    request_dir = tmp_path / "requests-v3"
    _write(request_dir / "structure.json", request)

    manifest = preflight_reviewer_requests(
        request_dir=request_dir,
        staging_root=ascii_staging_root,
        output_manifest=tmp_path / "manifest-v3.json",
    )

    assert manifest["dispatch_ready_count"] == 1
    dispatch = json.loads(
        Path(manifest["entries"][0]["dispatch_request_path"]).read_text(encoding="utf-8")
    )
    assert "program_preflight_checks" not in dispatch
    assert dispatch["objective_facts"]["structure_delta"]["computed_features"]["molecular_formula"] == "C2H6O"
    assert "PASS" not in json.dumps(dispatch["objective_facts"])


def test_preflight_accepts_unnumbered_structure_with_hash_bound_event_identity(
    tmp_path: Path,
    ascii_staging_root: Path,
) -> None:
    source = tmp_path / "unnumbered-source.png"
    render = tmp_path / "unnumbered-render.png"
    source.write_bytes(b"unnumbered-source")
    render.write_bytes(b"unnumbered-render")
    request = _v3_request(source, render)
    request["compound_label"] = None
    request["reaction_context"] = {
        "event_role_identity": build_event_role_identity(
            structure_id=request["structure_id"],
            segment_id=request["segment_id"],
            source_crop_sha256=request["source_crop_sha256"],
            sources=({
                "reaction_id": "scheme-2:event-II",
                "reaction_role": "PRODUCT",
                "figure_object_id": "scheme-2:product-II",
                "bbox_figure": [10, 20, 130, 100],
            },),
        ),
    }
    request_dir = tmp_path / "unnumbered-requests"
    _write(request_dir / "structure.json", request)

    manifest = preflight_reviewer_requests(
        request_dir=request_dir,
        staging_root=ascii_staging_root,
        output_manifest=tmp_path / "unnumbered-manifest.json",
    )

    assert manifest["dispatch_ready_count"] == 1
    assert manifest["blocked_count"] == 0
    dispatch = json.loads(
        Path(manifest["entries"][0]["dispatch_request_path"]).read_text(encoding="utf-8")
    )
    assert dispatch["compound_label"] is None
    assert dispatch["reaction_context"]["event_role_identity"]["reaction_role"] == "PRODUCT"


def test_preflight_still_blocks_when_label_and_event_identity_are_both_missing(
    tmp_path: Path,
    ascii_staging_root: Path,
) -> None:
    source = tmp_path / "unbound-source.png"
    render = tmp_path / "unbound-render.png"
    source.write_bytes(b"unbound-source")
    render.write_bytes(b"unbound-render")
    request = _v3_request(source, render)
    request["compound_label"] = None
    request_dir = tmp_path / "unbound-requests"
    _write(request_dir / "structure.json", request)

    manifest = preflight_reviewer_requests(
        request_dir=request_dir,
        staging_root=ascii_staging_root,
        output_manifest=tmp_path / "unbound-manifest.json",
    )

    assert manifest["dispatch_ready_count"] == 0
    assert "COMPOUND_LABEL_MISSING" in manifest["entries"][0]["blockers"]


def test_preflight_blocks_contaminated_reviewer_context(
    tmp_path: Path,
    ascii_staging_root: Path,
) -> None:
    source = tmp_path / "source.png"
    render = tmp_path / "render.png"
    source.write_bytes(b"source-image")
    render.write_bytes(b"render-image")
    request = _request(source, render)
    request["stereo_evidence"] = {"model_name": "MolScribe"}
    request_dir = tmp_path / "requests"
    _write(request_dir / "structure.json", request)

    manifest = preflight_reviewer_requests(
        request_dir=request_dir,
        staging_root=ascii_staging_root,
        output_manifest=tmp_path / "manifest.json",
    )

    assert manifest["dispatch_ready_count"] == 0
    assert manifest["blocked_count"] == 1
    assert "STEREO_EVIDENCE_CONTAMINATED" in manifest["entries"][0]["blockers"]
    assert not list((ascii_staging_root / "requests").glob("*.json"))


def test_preflight_is_idempotent_for_the_same_request_and_staging_root(
    tmp_path: Path,
    ascii_staging_root: Path,
) -> None:
    source = tmp_path / "source.png"
    render = tmp_path / "render.png"
    source.write_bytes(b"source-image")
    render.write_bytes(b"render-image")
    request_dir = tmp_path / "requests"
    _write(request_dir / "structure.json", _request(source, render))
    manifest_path = tmp_path / "manifest.json"

    first = preflight_reviewer_requests(
        request_dir=request_dir,
        staging_root=ascii_staging_root,
        output_manifest=manifest_path,
    )
    second = preflight_reviewer_requests(
        request_dir=request_dir,
        staging_root=ascii_staging_root,
        output_manifest=manifest_path,
    )

    assert second == first
    assert len(list((ascii_staging_root / "requests").glob("*.json"))) == 1
    assert len(list((ascii_staging_root / "evidence").glob("*"))) == 2


def test_dispatch_manifest_cannot_be_reused_after_canonical_request_changes(
    tmp_path: Path,
    ascii_staging_root: Path,
) -> None:
    source = tmp_path / "source.png"
    render = tmp_path / "render.png"
    source.write_bytes(b"source-image")
    render.write_bytes(b"render-image")
    canonical = _request(source, render)
    request_dir = tmp_path / "requests"
    _write(request_dir / "structure.json", canonical)
    manifest = preflight_reviewer_requests(
        request_dir=request_dir,
        staging_root=ascii_staging_root,
        output_manifest=tmp_path / "manifest.json",
    )
    changed = dict(canonical)
    changed["candidate_smiles"] = "CCN"

    _, blockers = validate_dispatch_manifest_entry(
        entry=manifest["entries"][0],
        canonical_request=changed,
    )

    assert "REVIEWER_DISPATCH_CANONICAL_HASH_MISMATCH" in blockers
