from __future__ import annotations

import sys
import json
from pathlib import Path

from chem_workflow.modules.quality_control import (
    CoverageAuditSettings,
    CoverageAuditor,
    GeneratorCandidateImportSettings,
    GeneratorCandidateImporter,
    LocalRepairCandidateImporter,
    LocalRepairCandidateImportSettings,
    ReactionAtomMappingSettings,
    ReactionAtomMappingValidator,
    StructureDeltaSettings,
    StructureDeltaValidator,
)
from chem_workflow.io import sha256_file, sha256_value
from chem_workflow.modules.structure_resolver.rdkit_adapter import JsonCommandRdkitComparator
from chem_workflow.modules.quality_control.provider import JsonCommandQualityProvider
from chem_workflow.modules.quality_control.structure_delta import _compare, _constraints
from chem_workflow.orchestration.run_context import RunContext


def _provider() -> JsonCommandQualityProvider:
    root = Path(__file__).resolve().parents[2]
    return JsonCommandQualityProvider(
        (
            sys.executable,
            "-X",
            "utf8",
            str(root / "tools" / "local_rdkit_quality_runner.py"),
        )
    )


def _write(path: Path, value: dict) -> Path:
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


def test_structure_delta_detects_wrong_fused_ring_attachment_and_formula() -> None:
    provider = _provider()
    correct_smiles = "CC(c1c2ccccc2cc2ccccc12)C"
    correct = provider.run({"operation": "structure_features", "smiles": correct_smiles})
    assert correct["status"] == "SUCCESS"
    formula = correct["molecular_formula"]
    constraints = _constraints(
        {
            "evidence_bundle_path": "paper-si-name",
            "systematic_name": f"2-(phenanthren-9-yl)propane; molecular formula {formula}",
        }
    )
    comparisons, issue_codes, overall = _compare(correct, constraints)
    assert comparisons["attachment_status"]["status"] == "PASS"
    assert comparisons["formula_status"]["status"] == "PASS"
    assert overall == "PASS"
    assert issue_codes == []

    wrong = provider.run(
        {"operation": "structure_features", "smiles": "CC(c1ccc2ccccc2c1)C"}
    )
    assert wrong["status"] == "SUCCESS"
    comparisons, issue_codes, overall = _compare(wrong, constraints)
    assert comparisons["attachment_status"]["status"] == "FAIL"
    assert "AROMATIC_ATTACHMENT_POINT_MISMATCH" in issue_codes
    assert "FORMULA_MISMATCH" in issue_codes
    assert overall == "FAIL"


def test_cip_target_is_executed_by_rdkit_not_encoded_as_at_or_atat() -> None:
    result = _provider().run(
        {
            "operation": "set_stereo_from_cip",
            "smiles": "CC(O)C(=O)O",
            "cip_targets": [{"atom_index": 1, "descriptor": "S"}],
        }
    )
    assert result["status"] == "SUCCESS"
    assert result["assignment_authority"] == "RDKIT_FROM_DOCUMENT_CIP_TARGET"
    assert result["assigned_centers"] == [{"atom_index": 1, "descriptor": "S"}]
    assert "@" in result["isomeric_smiles"]


def test_local_stereo_repair_candidate_reenters_resolved_structure_store(
    tmp_path,
    default_config,
) -> None:
    root = Path(__file__).resolve().parents[2]
    crop = tmp_path / "source.png"
    crop.write_bytes(b"source")
    repaired = "O[C@H]1C[C@H](Nc2ccccc2I)C[C@@H](c2ccccc2C)C1"
    targets = [
        {
            "source_locant": locant,
            "atom_index": atom_index,
            "descriptor": "R",
            "evidence_refs": ["si-page-62"],
        }
        for locant, atom_index in (("1", 1), ("3", 3), ("5", 13))
    ]
    resolved = _write(tmp_path / "resolved.json", {
        "document_id": "paper",
        "structures": [{
            "structure_id": "s-9",
            "segment_id": "seg-9",
            "compound_label": "9",
            "selected_smiles": "O[C@H]1C[C@@H](Nc2ccccc2I)C[C@H](c2ccccc2C)C1",
            "evidence_refs": ["original"],
        }],
    })
    state = _write(tmp_path / "state.json", {
        "document_id": "paper",
        "records": [{
            "structure_id": "s-9",
            "segment_id": "seg-9",
            "state": "LOCAL_REPAIR_REQUIRED",
            "history": [{
                "state": "LOCAL_REPAIR_REQUIRED",
                "reviewer_receipt_sha256": "a" * 64,
                "repaired_smiles_candidate": repaired,
                "stereo_cip_targets": targets,
            }],
        }],
    })
    request_dir = tmp_path / "requests"
    request_dir.mkdir()
    _write(request_dir / "s-9.json", {
        "structure_id": "s-9",
        "source_crop": str(crop),
        "source_crop_sha256": sha256_file(crop),
    })
    module = LocalRepairCandidateImporter(
        LocalRepairCandidateImportSettings(
            resolved_structures_path=resolved,
            state_machine_path=state,
            reviewer_requests_path=request_dir,
        ),
        rdkit_comparator=JsonCommandRdkitComparator((
            sys.executable,
            str(root / "tools" / "local_rdkit_review_runner.py"),
        )),
    )
    result = module.run(
        context=RunContext("local-repair-import", tmp_path / "run", default_config),
        dependencies={},
        input_fingerprint="fixture",
    )
    assert result.artifact["data"]["document_status"] == "IMPORT_COMPLETE"
    row = result.artifact["data"]["resolved_structures"][0]
    assert row["selection_source"] == "LOCAL_REPAIR"
    assert row["selected_smiles"] == repaired
    assert row["stereo_cip_targets"] == targets
    assert row["release_to_final"] is False


def test_reaction_mapping_excludes_declared_catalyst_from_main_substrate() -> None:
    result = _provider().run(
        {
            "operation": "reaction_mapping",
            "reactant_smiles": ["CCO", "[Na+]"],
            "product_smiles": ["CC=O"],
            "reactant_roles": ["substrate", "catalyst"],
        }
    )
    assert result["status"] == "SUCCESS"
    assert result["substrate_reactant_index"] == 0
    assert result["substrate_role"] == "substrate"
    assert result["role_assignment_status"] == "PASS"
    assert result["mapped_atom_ratio"] > 0


def test_general_iupac_locants_fail_closed_without_numbering_template() -> None:
    result = _provider().run(
        {"operation": "structure_features", "smiles": "Cc1cc(C)ccc1"}
    )
    constraints = _constraints(
        {
            "evidence_bundle_path": "si-name",
            "systematic_name": "1,3-dimethylbenzene",
        }
    )
    comparisons, issue_codes, overall = _compare(result, constraints)
    assert comparisons["substitution_status"]["status"] == "INSUFFICIENT_EVIDENCE"
    assert issue_codes == []
    assert overall == "INSUFFICIENT_EVIDENCE"


def test_guan_2024_2s_rejects_old_methyl_candidate_and_accepts_fluoro_identity() -> None:
    evidence = {
        "evidence_bundle_path": "anie202416313-si-pages-35-36",
        "systematic_name": "(S)-(2-Bromo-4-fluorophenyl)(phenyl)methanol (2s)",
        "source_excerpt": (
            "19F NMR (377 MHz, CDCl3) delta -112.74; HRMS (ESI): "
            "m/z calcd for C13H10BrFNaO [M+Na]+ = 302.9797, found 302.9798."
        ),
    }
    constraints = _constraints(evidence)
    provider = _provider()

    old_wrong = provider.run({
        "operation": "structure_features",
        "smiles": "Cc1ccc([C@@H](O)c2ccccc2)c(Br)c1",
    })
    comparisons, issue_codes, overall = _compare(old_wrong, constraints)
    assert comparisons["formula_status"]["status"] == "FAIL"
    assert comparisons["key_fragment_status"]["status"] == "FAIL"
    assert "FORMULA_MISMATCH" in issue_codes
    assert "KEY_FRAGMENT_MISSING" in issue_codes
    assert overall == "FAIL"

    corrected = provider.run({
        "operation": "structure_features",
        "smiles": "O[C@@H](c1ccccc1)c1ccc(F)cc1Br",
    })
    comparisons, issue_codes, overall = _compare(corrected, constraints)
    assert corrected["molecular_formula"] == "C13H10BrFO"
    assert comparisons["formula_status"]["status"] == "PASS"
    assert comparisons["key_fragment_status"]["status"] == "PASS"
    assert issue_codes == []
    assert overall == "INSUFFICIENT_EVIDENCE"


def test_quality_control_modules_emit_schema_valid_artifacts(
    tmp_path: Path, default_config: dict
) -> None:
    resolved = _write(
        tmp_path / "resolved.json",
        {
            "document_id": "paper-quality",
            "structures": [
                {
                    "structure_id": "structure-1",
                    "segment_id": "segment-1",
                    "compound_label": "2a",
                    "selected_smiles": "CCO",
                    "evidence_refs": ["source-structure-1"],
                }
            ],
        },
    )
    evidence = _write(
        tmp_path / "evidence.json",
        {
            "document_id": "paper-quality",
            "bundles": [
                {
                    "target_crop": {"segment_id": "segment-1"},
                    "systematic_name": "ethanol; molecular formula C2H6O",
                    "evidence_bundle_path": "si-name-2a",
                }
            ],
        },
    )
    delta = StructureDeltaValidator(
        StructureDeltaSettings(
            resolved_structures_path=resolved,
            candidate_evidence_path=evidence,
        ),
        provider=_provider(),
    ).run(
        context=RunContext("delta", tmp_path / "delta-run", default_config),
        dependencies={},
        input_fingerprint="fixture",
    )
    assert delta.artifact["data"]["records"][0]["comparisons"]["formula_status"]["status"] == "PASS"

    reactions = _write(
        tmp_path / "reactions.json",
        {
            "document_id": "paper-quality",
            "reactions": [
                {
                    "reaction_id": "reaction-1",
                    "structure_ids": ["structure-1"],
                    "reactant_smiles": ["CCO", "[Na+]"],
                    "product_smiles": ["CC=O"],
                    "reactant_roles": ["substrate", "catalyst"],
                    "evidence_refs": ["scheme-1"],
                }
            ],
        },
    )
    mapping = ReactionAtomMappingValidator(
        ReactionAtomMappingSettings(reactions_path=reactions),
        provider=_provider(),
    ).run(
        context=RunContext("mapping", tmp_path / "mapping-run", default_config),
        dependencies={},
        input_fingerprint="fixture",
    )
    mapping_row = mapping.artifact["data"]["records"][0]
    assert mapping_row["structure_ids"] == ["structure-1"]
    assert mapping_row["role_assignment_status"] == "PASS"

    inventory = _write(
        tmp_path / "inventory.json",
        {
            "document_id": "paper-quality",
            "targets": [
                {
                    "target_id": "reaction-1",
                    "record_class": "MAIN_TEXT_SCOPE",
                    "evidence_refs": ["scheme-1"],
                },
                {
                    "target_id": "optimization-1",
                    "record_class": "OPTIMIZATION",
                    "evidence_refs": ["table-1"],
                },
            ],
        },
    )
    extracted = _write(
        tmp_path / "extracted.json",
        {
            "document_id": "paper-quality",
            "records": [
                {
                    "reaction_id": "reaction-1",
                    "validation_status": "REACTION_VALID",
                }
            ],
        },
    )
    coverage = CoverageAuditor(
        CoverageAuditSettings(
            target_inventory_path=inventory,
            extraction_records_path=extracted,
        )
    ).run(
        context=RunContext("coverage", tmp_path / "coverage-run", default_config),
        dependencies={},
        input_fingerprint="fixture",
    )
    assert coverage.artifact["data"]["totals"]["discovered_count"] == 2
    assert coverage.artifact["data"]["totals"]["extracted_count"] == 1
    assert coverage.artifact["data"]["unaccounted_target_ids"] == ["optimization-1"]


def test_generator_import_never_selects_between_distinct_valid_graphs(
    tmp_path: Path, default_config: dict
) -> None:
    crop = tmp_path / "crop.png"
    crop.write_bytes(b"source-crop")
    request = {
        "request_contract": "chem_workflow.ai_structure_generator_request/v1",
        "structure_id": "structure-1",
        "segment_id": "segment-1",
        "source_crop": str(crop),
        "source_crop_sha256": sha256_file(crop),
    }
    resolved = _write(
        tmp_path / "resolved-generator.json",
        {
            "document_id": "paper-generator",
            "structures": [
                {
                    "structure_id": "structure-1",
                    "segment_id": "segment-1",
                    "compound_label": "2a",
                    "selected_smiles": None,
                    "evidence_refs": ["molscribe-failure"],
                }
            ],
        },
    )
    state = _write(
        tmp_path / "state-generator.json",
        {
            "document_id": "paper-generator",
            "records": [
                {
                    "structure_id": "structure-1",
                    "segment_id": "segment-1",
                    "state": "AI_GENERATION_VALIDATION_PENDING",
                }
            ],
        },
    )
    requests = _write(
        tmp_path / "requests-generator.json",
        {"document_id": "paper-generator", "requests": [request]},
    )
    receipt = {
        "response_contract": "chem_workflow.ai_structure_generator_response/v1",
        "structure_id": "structure-1",
        "request_sha256": sha256_value(request),
        "smiles_candidates": ["CCO", "CCN"],
        "core_scaffold": "two-carbon chain",
        "functional_groups": ["alcohol", "amine"],
        "substituents_and_positions": [],
        "stereo_claim": {},
        "expected_reaction_change": {},
        "uncertainties": ["source does not distinguish heteroatom"],
    }
    receipts = _write(
        tmp_path / "receipts-generator.json",
        {"responses": [receipt]},
    )
    root = Path(__file__).resolve().parents[2]
    comparator = JsonCommandRdkitComparator(
        (
            sys.executable,
            "-X",
            "utf8",
            str(root / "tools" / "local_rdkit_review_runner.py"),
        )
    )
    result = GeneratorCandidateImporter(
        GeneratorCandidateImportSettings(
            resolved_structures_path=resolved,
            state_machine_path=state,
            generator_requests_path=requests,
            generator_receipts_path=receipts,
        ),
        rdkit_comparator=comparator,
    ).run(
        context=RunContext("generator", tmp_path / "generator-run", default_config),
        dependencies={},
        input_fingerprint="fixture",
    )

    store = result.artifact["data"]["candidate_store"][0]
    assert store["resolution_status"] == "CANDIDATE_GRAPH_CONFLICT"
    assert store["selected_candidate_id"] is None
    resolved_row = result.artifact["data"]["resolved_structures"][0]
    assert resolved_row["selected_smiles"] is None
    assert resolved_row["release_to_final"] is False
