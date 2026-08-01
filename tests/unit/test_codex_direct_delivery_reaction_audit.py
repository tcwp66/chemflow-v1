from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path

from chem_workflow.modules.codex_direct_delivery import (
    CodexDirectDeliveryExporter,
    CodexDirectDeliverySettings,
)
from chem_workflow.modules.codex_direct_delivery.direct_ocsr import _authorize
from chem_workflow.modules.codex_direct_delivery.reaction_audit import (
    build_phosphine_borane_smiles,
    build_phosphonium_substrate_smiles,
    canonical_smiles,
)
from chem_workflow.modules.codex_direct_delivery.structure_audit import STRUCTURE_AUDIT_VERSION
from chem_workflow.orchestration.run_context import RunContext
from chem_workflow.statuses.common import ModuleStatus


IMAGE_SHA = "a" * 64
REACTANT_CROP_SHA = "b" * 64
PRODUCT_CROP_SHA = "c" * 64


def _evidence(value: str) -> dict:
    return {
        "value": value,
        "sources": [{
            "source_ref": "Table 2, displayed entry",
            "source_image_sha256": IMAGE_SHA,
            "source_excerpt": value,
        }],
    }


def _beta_gamma_assertion() -> dict:
    return {
        "assertion_id": "carbonyl_to_alkene_is_beta_gamma",
        "kind": "MIN_SHORTEST_PATH_BONDS",
        "anchor_smarts": "[C](=[O])[N]",
        "anchor_atom_index": 0,
        "target_smarts": "[C]=[C]",
        "target_atom_indices": [0, 1],
        "expected_min_bond_distance": 2,
    }


def _cip_codes(smiles: str) -> list[str]:
    from rdkit import Chem

    molecule = Chem.MolFromSmiles(smiles)
    assert molecule is not None
    Chem.AssignStereochemistry(molecule, force=True, cleanIt=True)
    return sorted(atom.GetProp("_CIPCode") for atom in molecule.GetAtoms() if atom.HasProp("_CIPCode"))


def _structure_audit(product: str, reactants: list[str]) -> dict:
    return {
        "audit_version": STRUCTURE_AUDIT_VERSION,
        "parse_status": "PASS",
        "connectivity_status": "PASS",
        "substitution_position_status": "PASS",
        "stereo_status": "PASS",
        "reaction_consistency_status": "PASS",
        "condition_status": "PASS",
        "source_mapping_status": "PASS",
        "release_status": "CODEX_DIRECT_AUDIT_PASS",
        "source_product_smiles": product,
        "source_reactant_smiles": list(reactants),
        "substitution_position_observations": [{
            "ring_anchor": "source-drawn aryl attachment",
            "source_positions": {"aryl_substituent": [1]},
            "status": "PASS",
        }],
        "stereo_cip_codes": _cip_codes(product),
        "visual_comparison": {
            "source_crop_sha256": PRODUCT_CROP_SHA,
            "backrender_path": "PENDING_TEST_BACKRENDER",
            "backrender_sha256": "0" * 64,
            "review_method": "fixture blinded source-to-backrender comparison",
            "checks": {
                "scaffold": "PASS",
                "bond_orders": "PASS",
                "ring_closures": "PASS",
                "components": "PASS",
                "substitution_positions": "PASS",
                "stereo_depiction": "PASS",
            },
        },
    }


def _record(substrate_smiles: str) -> dict:
    product = "CCC[C@H](CC(=O)Nc1ccccc1)c1ccccc1"
    reactants = [
        substrate_smiles,
        "c1ccccc1[I+]c2ccccc2.[B-](F)(F)(F)F",
    ]
    return {
        "reaction_id": "table2-3a",
        "scheme": "Table 2",
        "product_label": "3a",
        "reactant_smiles": reactants,
        "product_smiles": product,
        "yield": "78%",
        "ee": "97% ee",
        "dr": "",
        "er": ">20:1 rr",
        "conditions": "NiBr2·glyme, L*, 25 °C, Ar, 18 h",
        "stereo_status": "SOURCE_WEDGE_CONFIRMED",
        "codex_action": "REPAIRED_MOLSCRIBE",
        "codex_confidence": "NOT_CALIBRATED",
        "source_figure_id": "table-2",
        "source_image_sha256": IMAGE_SHA,
        "source_crop_sha256": PRODUCT_CROP_SHA,
        "source_candidate_id": "Table2:3a:MolScribe",
        "source_candidate_smiles": product,
        "repair_reason": "Product candidate was repaired after source-crop review.",
        "codex_review_note": "Product audit complete; this is a non-formal direct delivery.",
        "template_id": "table2-hydroarylation",
        "reactant_source_candidate_smiles": "*C=CCC(=O)N*",
        "reactant_source_image_sha256": IMAGE_SHA,
        "reactant_source_crop_sha256": REACTANT_CROP_SHA,
        "reactant_repair_reason": "Template-side crop establishes the substrate-side alkene.",
        "reactant_review_note": "Reactant template audited separately from the product cards.",
        "reaction_audit": {
            "audit_status": "CODEX_REACTION_AUDIT_PASS",
            "template_id": "table2-hydroarylation",
            "substrate_reactant_index": 0,
            "atom_conservation_rule": "SUBSTRATE_HEAVY_ATOMS_PRESERVED",
            "minimum_product_heavy_atom_delta": 6,
            "topology_assertions": [_beta_gamma_assertion()],
            "graph_assertion": {
                "assertion_id": "table2-substrate-exact-graph",
                "kind": "EXACT_REACTANT_COMPONENT",
                "expected_substrate_smiles": substrate_smiles,
            },
            "condition_requirements": ["NiBr2·glyme", "25 °C", "18 h"],
            "codex_review_note": "All substrate atoms map into product; aryl addition accounts for six heavy atoms.",
        },
        "structure_audit": _structure_audit(product, reactants),
        "field_evidence": {
            "yield": _evidence("78%"),
            "ee": _evidence("97% ee"),
            "er": _evidence(">20:1 rr"),
            "conditions": _evidence("NiBr2·glyme, L*, 25 °C, Ar, 18 h"),
        },
    }


def _decision(pdf_sha: str, substrate_smiles: str) -> dict:
    return {
        "decision_schema": "chem_workflow.codex_direct_decisions/v4",
        "document_id": "audit-fixture",
        "source_pdf_sha256": pdf_sha,
        "delivery_mode": "CODEX_DIRECT_DELIVERY",
        "codex_model": "fixture",
        "template_audits": [{
            "template_id": "table2-hydroarylation",
            "source_figure_id": "table-2",
            "source_image_sha256": IMAGE_SHA,
            "reactant_template_crop_sha256": REACTANT_CROP_SHA,
            "product_template_crop_sha256": PRODUCT_CROP_SHA,
            "reactant_role_status": "CODEX_VISUALLY_CONFIRMED",
            "product_role_status": "CODEX_VISUALLY_CONFIRMED",
            "reactant_core_smarts": "[C]=[C]",
            "required_topology_assertions": [_beta_gamma_assertion()],
            "codex_review_note": "Template roles were audited from separate source-side crops.",
        }],
        "raw_ocsr_artifacts": [],
        "records": [_record(substrate_smiles)],
    }


def _v5_structure_review(
    *,
    reaction_id: str,
    structure_key: str,
    smiles: str,
    crop_sha: str,
    backrender_sha: str,
) -> dict:
    from rdkit import Chem
    from rdkit.Chem import rdMolDescriptors

    molecule = Chem.MolFromSmiles(smiles)
    assert molecule is not None
    formula = rdMolDescriptors.CalcMolFormula(molecule)
    return {
        "structure_key": structure_key,
        "reaction_ids": [reaction_id],
        "review_status": "ACCEPTED_MOLSCRIBE",
        "review_note": "Fixture source crop, SI identity, and blinded backrender review completed.",
        "emitted_smiles": smiles,
        "source_evidence": {
            "source_crop_sha256": crop_sha,
            "source_reference": "Table 2, displayed structure",
            "si_reference": "Supporting Information, experimental entry",
            "source_page": 1,
            "si_identity_evidence": {
                "kind": "SI_FORMULA",
                "status": "PASS",
                "source_value": formula,
                "source_formula": formula,
            },
        },
        "backrender_sha256": backrender_sha,
        "visual_checks": {
            "scaffold": "PASS",
            "bond_orders": "PASS",
            "ring_closures": "PASS",
            "components": "PASS",
            "visible_protecting_groups": "PASS",
            "substitution_positions": "PASS",
            "stereo_depiction": "PASS",
        },
        "visible_group_inventory": {
            "status": "NO_ABBREVIATIONS_VISIBLE",
            "groups": [],
        },
    }


def _v5_coverage(record: dict, audit: dict) -> dict:
    reaction_id = record["reaction_id"]
    status = record["delivery_status"]
    if status == "PARTIAL_EVIDENCE":
        return {
            "status": "COMPLETE",
            "review_level": "STRUCTURE_LEVEL_OR_UNRESOLVED",
            "reviewed_reaction_ids": [reaction_id],
            "structure_reviews": [{
                "structure_key": f"{reaction_id}:unresolved",
                "reaction_ids": [reaction_id],
                "review_status": "UNRESOLVED",
                "review_note": "Fixture source review found unresolved structure evidence.",
            }],
        }
    reviews = [
        _v5_structure_review(
            reaction_id=reaction_id,
            structure_key=f"{reaction_id}:reactant:{index}",
            smiles=smiles,
            crop_sha=REACTANT_CROP_SHA,
            backrender_sha=audit["visual_comparison"]["backrender_sha256"],
        )
        for index, smiles in enumerate(record["reactant_smiles"])
    ]
    reviews.append(_v5_structure_review(
        reaction_id=reaction_id,
        structure_key=f"{reaction_id}:product",
        smiles=record["product_smiles"],
        crop_sha=PRODUCT_CROP_SHA,
        backrender_sha=audit["visual_comparison"]["backrender_sha256"],
    ))
    return {
        "status": "COMPLETE",
        "review_level": "STEPWISE_SOURCE_SI_AUDITED",
        "reviewed_reaction_ids": [reaction_id],
        "structure_reviews": reviews,
        "reaction_reviews": [{
            "reaction_id": reaction_id,
            "review_status": "PASS",
            "record_scope": "ONE_SEMANTIC_REACTION_EVENT",
            "semantic_event_id": "semantic-event-1",
            "event_evidence_basis": [{
                "source_type": "SI_PROCEDURE",
                "source_reference": "Supporting Information, experimental entry SI-1",
            }],
            "source_step_ids": ["SI-1"],
            "source_arrow_count": 1,
            "operation_scope": "SINGLE_OPERATION",
            "yield_scope": "STEP_SPECIFIC",
            "conditions_encoding_status": "UTF8_NORMALIZED",
            "sequence_continuity_status": "PASS",
            "sequence_context": {
                "predecessor_status": "NOT_APPLICABLE",
                "successor_status": "NOT_APPLICABLE",
            },
        }],
    }


def _policy(pdf_sha: str) -> dict:
    return {
        "codex_direct_delivery_overrides": [{
            "override_id": "fixture-direct",
            "document_id": "audit-fixture",
            "source_pdf_sha256": pdf_sha,
            "delivery_mode": "CODEX_DIRECT_DELIVERY",
            "authorized_by_user": True,
            "scope": "THIS_DOCUMENT_SHA256_ONLY",
        }],
    }


def _phosphonium_assertion(neutral_product: str, expected_substrate: str) -> dict:
    return {
        "assertion_id": "fig2-phosphonium-retained-core",
        "kind": "PHOSPHONIUM_DEPARTURE_TO_PRODUCT",
        "expected_substrate_smiles": expected_substrate,
        "expected_product_core_smiles": neutral_product,
        "expected_departing_ligand_smiles": "c1ccccc1",
        "expected_counterion_smiles": "[I-]",
        "counterion_reactant_index": 1,
        "product_derivatization": "NONE",
        "phosphorus_index": 1,
        "departing_ligand_attachment_atom_index": 0,
    }


def _configure_phosphonium_record(decision: dict, substrate_smiles: str) -> None:
    neutral_product = "COc1ccc(P(c2ccccc2)c2ccccc2)cc1"
    departure = {
        "departure_id": "documented_phenyl_departure",
        "anchor_smarts": "[P+]-c1ccccc1",
        "anchor_atom_index": 0,
        "departing_atom_indices": [1, 2, 3, 4, 5, 6],
    }
    topology = [{
        "assertion_id": "p_to_departing_aryl",
        "kind": "MIN_SHORTEST_PATH_BONDS",
        "anchor_smarts": "[P+]",
        "anchor_atom_index": 0,
        "target_smarts": "[P+]-[c]",
        "target_atom_indices": [1],
        "expected_min_bond_distance": 1,
    }]
    template = decision["template_audits"][0]
    template.update({
        "reactant_core_smarts": "[P+]",
        "required_topology_assertions": topology,
        "permitted_departure": departure,
    })
    record = decision["records"][0]
    record.update({
        "reactant_smiles": [substrate_smiles, "[I-]"],
        "product_smiles": neutral_product,
        "source_candidate_smiles": neutral_product,
        "reactant_source_candidate_smiles": "[Ph3PAr]+ I-",
        "conditions": "DIPEA, DMA:H2O (9:1), 405 nm, 24 h",
        "field_evidence": {
            "yield": _evidence("78%"),
            "ee": _evidence("97% ee"),
            "er": _evidence(">20:1 rr"),
            "conditions": _evidence("DIPEA, DMA:H2O (9:1), 405 nm, 24 h"),
        },
        "reaction_audit": {
            "audit_status": "CODEX_REACTION_AUDIT_PASS",
            "template_id": "table2-hydroarylation",
            "substrate_reactant_index": 0,
            "atom_conservation_rule": "SUBSTRATE_HEAVY_ATOMS_PRESERVED",
            "minimum_product_heavy_atom_delta": 0,
            "topology_assertions": topology,
            "permitted_departure": departure,
            "graph_assertion": _phosphonium_assertion(neutral_product, build_phosphonium_substrate_smiles(neutral_product, "c1ccccc1")),
            "condition_requirements": ["DIPEA", "405 nm", "24 h"],
            "codex_review_note": "The template depicts a tetraarylphosphonium iodide and a phenyl departure.",
        },
    })


def _run(
    tmp_path: Path,
    default_config: dict,
    substrate_smiles: str,
    *,
    decision_schema: str = "chem_workflow.codex_direct_decisions/v4",
    decision_mutator=None,
    post_audit_mutator=None,
    coverage_mutator=None,
    global_authorization: bool = False,
):
    pdf_path = tmp_path / "paper.pdf"
    pdf_path.write_bytes(b"fixture PDF")
    pdf_sha = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
    decisions_path = tmp_path / "decisions.json"
    policy_path = tmp_path / "release_policy.yaml"
    decision = _decision(pdf_sha, substrate_smiles)
    decision["decision_schema"] = decision_schema
    if decision_mutator is not None:
        decision_mutator(decision)
    record = decision["records"][0]
    audit = record["structure_audit"]
    audit["source_product_smiles"] = record["product_smiles"]
    audit["source_reactant_smiles"] = list(record["reactant_smiles"])
    audit["stereo_cip_codes"] = _cip_codes(record["product_smiles"])
    backrender = tmp_path / "fixture-backrender.png"
    backrender.write_bytes(b"fixture RDKit backrender")
    audit["visual_comparison"]["backrender_path"] = str(backrender)
    audit["visual_comparison"]["backrender_sha256"] = hashlib.sha256(backrender.read_bytes()).hexdigest()
    if post_audit_mutator is not None:
        post_audit_mutator(decision)
    if decision_schema == "chem_workflow.codex_direct_decisions/v5":
        decision["codex_review_coverage"] = _v5_coverage(record, audit)
        if coverage_mutator is not None:
            coverage_mutator(decision)
    decisions_path.write_text(json.dumps(decision), encoding="utf-8")
    if global_authorization:
        policy_text = (
            "codex_direct_delivery_global_authorization:\n"
            "  override_id: fixture-all-documents\n"
            "  authorized_by_user: true\n"
            "  delivery_mode: CODEX_DIRECT_DELIVERY\n"
            "  scope: ALL_DOCUMENTS\n"
        )
    else:
        policy_text = (
            "codex_direct_delivery_overrides:\n"
            "  - override_id: fixture-direct\n"
            "    document_id: audit-fixture\n"
            f"    source_pdf_sha256: {pdf_sha}\n"
            "    delivery_mode: CODEX_DIRECT_DELIVERY\n"
            "    authorized_by_user: true\n"
            "    scope: THIS_DOCUMENT_SHA256_ONLY\n"
        )
    policy_path.write_text(policy_text, encoding="utf-8")
    module = CodexDirectDeliveryExporter(
        CodexDirectDeliverySettings(decisions_path, pdf_path, policy_path)
    )
    return module.run(
        context=RunContext("direct-audit", tmp_path / "run", default_config),
        dependencies={},
        input_fingerprint="fixture",
    )


def test_direct_delivery_requires_template_side_reaction_audit_and_emits_uncalibrated_confidence(tmp_path: Path, default_config: dict):
    result = _run(tmp_path, default_config, "CC/C=C/CC(=O)Nc1ccccc1")

    assert result.status is ModuleStatus.SUCCESS
    assert result.artifact["data"]["completion_status"] == "COMPLETE_AUDITED"
    assert result.artifact["data"]["is_complete"] is True
    data = result.artifact["data"]
    assert data["reaction_audit_version"] == "2.1.0"
    assert data["structure_audit_version"] == STRUCTURE_AUDIT_VERSION
    assert data["completion_status"] == "COMPLETE_AUDITED"
    assert data["is_complete"] is True
    with Path(data["csv_path"]).open("r", encoding="utf-8-sig", newline="") as handle:
        row = next(csv.DictReader(handle))
    assert row["codex_confidence"] == "NOT_CALIBRATED"
    manifest = json.loads(Path(data["manifest_json"]).read_text(encoding="utf-8"))
    assert manifest["reaction_audit"] == {
        "version": "2.1.0",
        "status": "PASSED_FOR_ALL_RECORDS",
        "template_count": 1,
        "record_count": 1,
        "condition_warning_count": 0,
        "condition_warning_record_count": 0,
        "confidence_semantics": "NOT_CALIBRATED",
        "structure_audit_version": STRUCTURE_AUDIT_VERSION,
        "source_to_backrender_review_status": "PASSED_FOR_ALL_RECORDS",
        "structure_identity_uniqueness": {
            "status": "PASS",
            "rule_id": "SAME_STRUCTURE_DIFFERENT_LABEL_CONFLICT",
            "conflict_count": 0,
            "note": "Repeated structures are allowed only when every record uses the same product_label.",
        },
    }


def test_direct_delivery_v5_exports_source_confirmed_partial_row_with_codex_smiles(tmp_path: Path, default_config: dict):
    def partial(decision: dict) -> None:
        record = decision["records"][0]
        record.update({
            "delivery_status": "PARTIAL_EVIDENCE",
            "unresolved_fields": ["stereo_status: source evidence not independently resolved"],
        })
        record["structure_audit"] = {
            "parse_status": "NOT_AVAILABLE",
            "connectivity_status": "NOT_AVAILABLE",
            "substitution_position_status": "NOT_AVAILABLE",
            "stereo_status": "NOT_AVAILABLE",
            "reaction_consistency_status": "REVIEW",
            "condition_status": "SOURCE_PARTIAL",
            "source_mapping_status": "PASS",
            "release_status": "PARTIAL_EVIDENCE",
        }

    result = _run(
        tmp_path,
        default_config,
        "CC/C=C/CC(=O)Nc1ccccc1",
        decision_schema="chem_workflow.codex_direct_decisions/v5",
        post_audit_mutator=partial,
    )

    assert result.status is ModuleStatus.REVIEW_REQUIRED
    data = result.artifact["data"]
    assert data["completion_status"] == "PARTIAL_EVIDENCE"
    assert data["is_complete"] is False
    assert data["incomplete_record_count"] == 1
    with Path(result.artifact["data"]["csv_path"]).open("r", encoding="utf-8-sig", newline="") as handle:
        row = next(csv.DictReader(handle))
    assert row["reaction_id"] == "table2-3a"
    assert row["reactant_smiles"] and row["product_smiles"] and row["reaction_smiles"]
    record = json.loads(Path(result.artifact["data"]["records_jsonl"]).read_text(encoding="utf-8").splitlines()[0])
    assert record["delivery_status"] == "PARTIAL_EVIDENCE"
    assert record["condition_audit"]["warnings"] == []
    assert record["unresolved_fields"]
    manifest = json.loads(Path(data["manifest_json"]).read_text(encoding="utf-8"))
    assert manifest["completion"]["completion_status"] == "PARTIAL_EVIDENCE"
    assert manifest["completion"]["is_complete"] is False


def test_direct_delivery_v5_complete_review_reports_passed_backrender_status(tmp_path: Path, default_config: dict):
    def complete(decision: dict) -> None:
        record = decision["records"][0]
        record["delivery_status"] = "COMPLETE_AUDITED"
        record["unresolved_fields"] = []
        record["structure_audit"]["release_status"] = "COMPLETE_AUDITED"

    result = _run(
        tmp_path,
        default_config,
        "CC/C=C/CC(=O)Nc1ccccc1",
        decision_schema="chem_workflow.codex_direct_decisions/v5",
        post_audit_mutator=complete,
    )

    assert result.status is ModuleStatus.SUCCESS
    manifest = json.loads(Path(result.artifact["data"]["manifest_json"]).read_text(encoding="utf-8"))
    assert manifest["reaction_audit"]["source_to_backrender_review_status"] == "PASSED_FOR_ALL_RECORDS"


def test_direct_delivery_v5_downgrades_missing_structure_review_without_suppressing_row(tmp_path: Path, default_config: dict):
    def complete(decision: dict) -> None:
        record = decision["records"][0]
        record["delivery_status"] = "COMPLETE_AUDITED"
        record["unresolved_fields"] = []
        record["structure_audit"]["release_status"] = "COMPLETE_AUDITED"

    def omit_reactant_review(decision: dict) -> None:
        decision["codex_review_coverage"]["structure_reviews"].pop(0)

    result = _run(
        tmp_path,
        default_config,
        "CC/C=C/CC(=O)Nc1ccccc1",
        decision_schema="chem_workflow.codex_direct_decisions/v5",
        post_audit_mutator=complete,
        coverage_mutator=omit_reactant_review,
    )

    assert result.status is ModuleStatus.REVIEW_REQUIRED
    assert result.artifact["data"]["completion_status"] == "PARTIAL_EVIDENCE"
    manifest = json.loads(Path(result.artifact["data"]["manifest_json"]).read_text(encoding="utf-8"))
    assert "without its own accepted/recovered source/SI/backrender review" in manifest["reaction_audit"]["review_coverage_gaps"][0]


def test_direct_delivery_v5_downgrades_missing_visible_pmb_fragment_without_suppressing_row(tmp_path: Path, default_config: dict):
    def complete(decision: dict) -> None:
        record = decision["records"][0]
        record["delivery_status"] = "COMPLETE_AUDITED"
        record["unresolved_fields"] = []
        record["structure_audit"]["release_status"] = "COMPLETE_AUDITED"

    def claim_pmb(decision: dict) -> None:
        product_review = decision["codex_review_coverage"]["structure_reviews"][-1]
        product_review["visible_group_inventory"] = {
            "status": "ALL_VISIBLE_GROUPS_AUDITED",
            "groups": [{
                "source_token": "PMB",
                "expected_smarts": "COc1ccc(CO)cc1",
                "source_status": "PASS",
                "si_status": "PASS",
            }],
        }

    result = _run(
        tmp_path,
        default_config,
        "CC/C=C/CC(=O)Nc1ccccc1",
        decision_schema="chem_workflow.codex_direct_decisions/v5",
        post_audit_mutator=complete,
        coverage_mutator=claim_pmb,
    )

    assert result.status is ModuleStatus.REVIEW_REQUIRED
    manifest = json.loads(Path(result.artifact["data"]["manifest_json"]).read_text(encoding="utf-8"))
    assert "lacks visible group 'PMB'" in manifest["reaction_audit"]["review_coverage_gaps"][0]


def test_direct_delivery_v5_downgrades_ambiguous_operation_boundary_without_suppressing_row(tmp_path: Path, default_config: dict):
    def complete(decision: dict) -> None:
        record = decision["records"][0]
        record["delivery_status"] = "COMPLETE_AUDITED"
        record["unresolved_fields"] = []
        record["structure_audit"]["release_status"] = "COMPLETE_AUDITED"
        record["conditions"] = "K2OsO4璺疕2O, -78 °C"

    def collapse(decision: dict) -> None:
        review = decision["codex_review_coverage"]["reaction_reviews"][0]
        review["source_arrow_count"] = 2
        review["source_step_ids"] = ["SI-1", "SI-2"]

    result = _run(
        tmp_path,
        default_config,
        "CC/C=C/CC(=O)Nc1ccccc1",
        decision_schema="chem_workflow.codex_direct_decisions/v5",
        post_audit_mutator=complete,
        coverage_mutator=collapse,
    )

    assert result.status is ModuleStatus.REVIEW_REQUIRED
    manifest = json.loads(Path(result.artifact["data"]["manifest_json"]).read_text(encoding="utf-8"))
    assert "exactly one source_step_id" in manifest["reaction_audit"]["review_coverage_gaps"][0]


def test_direct_delivery_v5_accepts_semantic_si_event_without_drawn_arrow(tmp_path: Path, default_config: dict):
    def complete(decision: dict) -> None:
        record = decision["records"][0]
        record["delivery_status"] = "COMPLETE_AUDITED"
        record["unresolved_fields"] = []
        record["structure_audit"]["release_status"] = "COMPLETE_AUDITED"

    def use_si_only_event(decision: dict) -> None:
        review = decision["codex_review_coverage"]["reaction_reviews"][0]
        review["source_arrow_count"] = 0
        review["event_evidence_basis"] = [{
            "source_type": "SI_PROCEDURE",
            "source_reference": "Supporting Information, titled procedure for SI-1",
        }]

    result = _run(
        tmp_path,
        default_config,
        "CC/C=C/CC(=O)Nc1ccccc1",
        decision_schema="chem_workflow.codex_direct_decisions/v5",
        post_audit_mutator=complete,
        coverage_mutator=use_si_only_event,
    )

    assert result.status is ModuleStatus.SUCCESS
    assert result.artifact["data"]["completion_status"] == "COMPLETE_AUDITED"


def test_direct_delivery_v5_downgrades_mojibake_conditions_without_suppressing_row(tmp_path: Path, default_config: dict):
    def complete_with_bad_encoding(decision: dict) -> None:
        record = decision["records"][0]
        record["delivery_status"] = "COMPLETE_AUDITED"
        record["unresolved_fields"] = []
        record["structure_audit"]["release_status"] = "COMPLETE_AUDITED"
        record["conditions"] = "K2OsO4\ufffdH2O, -78 °C"

    result = _run(
        tmp_path,
        default_config,
        "CC/C=C/CC(=O)Nc1ccccc1",
        decision_schema="chem_workflow.codex_direct_decisions/v5",
        post_audit_mutator=complete_with_bad_encoding,
    )

    assert result.status is ModuleStatus.REVIEW_REQUIRED
    manifest = json.loads(Path(result.artifact["data"]["manifest_json"]).read_text(encoding="utf-8"))
    assert "contain likely mojibake" in manifest["reaction_audit"]["review_coverage_gaps"][0]


def test_direct_delivery_v5_replaces_invalid_molscribe_smiles_with_codex_smiles(tmp_path: Path, default_config: dict):
    def invalid_complete(decision: dict) -> None:
        record = decision["records"][0]
        resolved_reactants = list(record["reactant_smiles"])
        resolved_product = record["product_smiles"]
        record.update({
            "reactant_smiles": ["not-a-smiles"],
            "product_smiles": "also-not-a-smiles",
            "codex_resolved_reactant_smiles": resolved_reactants,
            "codex_resolved_product_smiles": resolved_product,
            "delivery_status": "PARTIAL_EVIDENCE",
            "unresolved_fields": ["source-to-backrender review: MolScribe candidate replaced by Codex"],
        })
        record["structure_audit"] = {
            "parse_status": "NOT_AVAILABLE",
            "connectivity_status": "NOT_AVAILABLE",
            "substitution_position_status": "NOT_AVAILABLE",
            "stereo_status": "NOT_AVAILABLE",
            "reaction_consistency_status": "REVIEW",
            "condition_status": "SOURCE_PARTIAL",
            "source_mapping_status": "PASS",
            "release_status": "PARTIAL_EVIDENCE",
        }

    result = _run(
        tmp_path,
        default_config,
        "CC/C=C/CC(=O)Nc1ccccc1",
        decision_schema="chem_workflow.codex_direct_decisions/v5",
        post_audit_mutator=invalid_complete,
    )

    assert result.status is ModuleStatus.REVIEW_REQUIRED
    assert result.artifact["data"]["completion_status"] == "PARTIAL_EVIDENCE"
    with Path(result.artifact["data"]["csv_path"]).open("r", encoding="utf-8-sig", newline="") as handle:
        row = next(csv.DictReader(handle))
    assert row["reactant_smiles"] and row["product_smiles"]
    assert "not-a-smiles" not in row["reaction_smiles"]


def test_direct_delivery_v5_exports_handoff_without_complete_codex_review_coverage(tmp_path: Path, default_config: dict):
    def partial(decision: dict) -> None:
        record = decision["records"][0]
        record.update({
            "delivery_status": "PARTIAL_EVIDENCE",
            "unresolved_fields": ["source-to-backrender review: pending"],
        })
        record["structure_audit"] = {
            "parse_status": "NOT_AVAILABLE", "connectivity_status": "NOT_AVAILABLE",
            "substitution_position_status": "NOT_AVAILABLE", "stereo_status": "NOT_AVAILABLE",
            "reaction_consistency_status": "REVIEW", "condition_status": "SOURCE_PARTIAL",
            "source_mapping_status": "PASS", "release_status": "PARTIAL_EVIDENCE",
        }

    def remove_coverage(decision: dict) -> None:
        decision["codex_review_coverage"] = {"status": "NOT_STARTED"}

    result = _run(
        tmp_path, default_config, "CC/C=C/CC(=O)Nc1ccccc1",
        decision_schema="chem_workflow.codex_direct_decisions/v5",
        post_audit_mutator=partial,
        coverage_mutator=remove_coverage,
    )

    assert result.status is ModuleStatus.REVIEW_REQUIRED
    manifest = json.loads(Path(result.artifact["data"]["manifest_json"]).read_text(encoding="utf-8"))
    assert "codex_review_coverage.status must be COMPLETE" in manifest["reaction_audit"]["review_coverage_gaps"][0]


def test_direct_delivery_v3_emits_source_bound_rdkit_readable_candidate_without_v4_audit(tmp_path: Path, default_config: dict):
    def legacy(decision: dict) -> None:
        decision.pop("template_audits")
        record = decision["records"][0]
        record["codex_action"] = "ACCEPTED_MOLSCRIBE"

    result = _run(
        tmp_path,
        default_config,
        "CC/C=C/CC(=O)Nc1ccccc1",
        decision_schema="chem_workflow.codex_direct_decisions/v3",
        decision_mutator=legacy,
    )

    assert result.status is ModuleStatus.REVIEW_REQUIRED
    assert result.artifact["data"]["completion_status"] == "LEGACY_AUDIT_INCOMPLETE"
    assert result.artifact["data"]["is_complete"] is False
    with Path(result.artifact["data"]["csv_path"]).open("r", encoding="utf-8-sig", newline="") as handle:
        row = next(csv.DictReader(handle))
    assert row["product_smiles"] == "CCC[C@H](CC(=O)Nc1ccccc1)c1ccccc1"
    manifest = json.loads(Path(result.artifact["data"]["manifest_json"]).read_text(encoding="utf-8"))
    assert manifest["decision_schema"] == "chem_workflow.codex_direct_decisions/v3"
    assert manifest["reaction_audit"]["status"] == "LEGACY_SOURCE_BOUND_CANDIDATES"


def test_direct_delivery_rejects_source_graph_mismatch_after_rdkit_parse(tmp_path: Path, default_config: dict):
    def mismatch(decision: dict) -> None:
        decision["records"][0]["structure_audit"]["source_product_smiles"] = "CCO"

    result = _run(
        tmp_path,
        default_config,
        "CC/C=C/CC(=O)Nc1ccccc1",
        post_audit_mutator=mismatch,
    )

    assert result.status is ModuleStatus.FAILED
    assert result.artifact["issues"][0]["code"] == "STRUCTURE_AUDIT_FAILED"
    assert "not graph-isomorphic" in result.artifact["issues"][0]["message"]


def test_direct_delivery_rejects_unresolved_substitution_position_visual_check(tmp_path: Path, default_config: dict):
    def unresolved(decision: dict) -> None:
        decision["records"][0]["structure_audit"]["visual_comparison"]["checks"]["substitution_positions"] = "REVIEW"

    result = _run(
        tmp_path,
        default_config,
        "CC/C=C/CC(=O)Nc1ccccc1",
        post_audit_mutator=unresolved,
    )

    assert result.status is ModuleStatus.FAILED
    assert result.artifact["issues"][0]["code"] == "STRUCTURE_AUDIT_FAILED"
    assert "unresolved values" in result.artifact["issues"][0]["message"]


def test_direct_delivery_rejects_cip_claim_that_disagrees_with_emitted_smiles(tmp_path: Path, default_config: dict):
    def wrong_cip(decision: dict) -> None:
        decision["records"][0]["structure_audit"]["stereo_cip_codes"] = ["S"]

    result = _run(
        tmp_path,
        default_config,
        "CC/C=C/CC(=O)Nc1ccccc1",
        post_audit_mutator=wrong_cip,
    )

    assert result.status is ModuleStatus.FAILED
    assert result.artifact["issues"][0]["code"] == "STRUCTURE_AUDIT_FAILED"
    assert "does not match RDKit CIP" in result.artifact["issues"][0]["message"]


def test_direct_delivery_accepts_explicit_user_authorized_all_documents_scope(tmp_path: Path, default_config: dict):
    result = _run(
        tmp_path,
        default_config,
        "CC/C=C/CC(=O)Nc1ccccc1",
        global_authorization=True,
    )

    assert result.status is ModuleStatus.SUCCESS
    manifest = json.loads(Path(result.artifact["data"]["manifest_json"]).read_text(encoding="utf-8"))
    assert manifest["authorization_override_id"] == "fixture-all-documents"
    assert manifest["authorization_scope"] == "ALL_DOCUMENTS"


def test_direct_delivery_blocks_same_product_smiles_under_distinct_product_labels(tmp_path: Path, default_config: dict):
    def duplicate_with_new_label(decision: dict) -> None:
        decision["records"][0]["delivery_status"] = "PARTIAL_EVIDENCE"
        decision["records"][0]["unresolved_fields"] = ["fixture source review"]
        duplicate = json.loads(json.dumps(decision["records"][0]))
        duplicate["reaction_id"] = "table2-3b"
        duplicate["product_label"] = "3b"
        duplicate["delivery_status"] = "PARTIAL_EVIDENCE"
        duplicate["unresolved_fields"] = ["fixture duplicate source review"]
        decision["records"].append(duplicate)

    result = _run(
        tmp_path,
        default_config,
        "CC/C=C/CC(=O)Nc1ccccc1",
        decision_schema="chem_workflow.codex_direct_decisions/v5",
        decision_mutator=duplicate_with_new_label,
    )

    assert result.status is ModuleStatus.FAILED
    issue = result.artifact["issues"][0]
    assert issue["code"] == "SAME_STRUCTURE_DIFFERENT_LABEL_CONFLICT"
    assert issue["details"]["conflicts"][0]["product_labels"] == ["3a", "3b"]


def test_v5_removes_unconfirmed_product_and_precursor_stereo_tags(
    tmp_path: Path,
    default_config: dict,
) -> None:
    wrong_product = (
        "O[C@H]1C[C@@H](Nc2ccccc2I)C[C@H](c2ccccc2C)C1"
    )
    prochiral_reactant = "O=C1CC[C@H](c2ccccc2)CC1=O"

    def unsafe_stereo(decision: dict) -> None:
        record = decision["records"][0]
        record["delivery_status"] = "PARTIAL_EVIDENCE"
        record["unresolved_fields"] = ["stereo evidence not yet reviewed"]
        record["product_smiles"] = wrong_product
        record["codex_resolved_product_smiles"] = wrong_product
        record["reactant_smiles"][0] = prochiral_reactant
        record["codex_resolved_reactant_smiles"] = list(record["reactant_smiles"])
        record["structure_audit"]["stereo_status"] = "NOT_AVAILABLE"

    result = _run(
        tmp_path,
        default_config,
        "CC/C=C/CC(=O)Nc1ccccc1",
        decision_schema="chem_workflow.codex_direct_decisions/v5",
        decision_mutator=unsafe_stereo,
    )

    assert result.status is ModuleStatus.REVIEW_REQUIRED
    with Path(result.artifact["data"]["csv_path"]).open(
        "r",
        encoding="utf-8-sig",
        newline="",
    ) as handle:
        row = next(csv.DictReader(handle))
    assert "@" not in row["product_smiles"]
    assert "@" not in row["reactant_smiles"]
    delivered = json.loads(
        Path(result.artifact["data"]["records_jsonl"])
        .read_text(encoding="utf-8")
        .splitlines()[0]
    )
    assert (
        delivered["unconfirmed_isomeric_smiles"]["product_smiles"]
        == wrong_product
    )
    assert (
        delivered["unconfirmed_isomeric_smiles"]["reactant_smiles"][0]
        == prochiral_reactant
    )


def test_direct_delivery_allows_same_product_label_across_distinct_reaction_events(tmp_path: Path, default_config: dict):
    def repeated_product(decision: dict) -> None:
        decision["records"][0]["delivery_status"] = "PARTIAL_EVIDENCE"
        decision["records"][0]["unresolved_fields"] = ["fixture source review"]
        duplicate = json.loads(json.dumps(decision["records"][0]))
        duplicate["reaction_id"] = "scheme2-gram-scale-3a"
        duplicate["delivery_status"] = "PARTIAL_EVIDENCE"
        duplicate["unresolved_fields"] = ["fixture repeated-event source review"]
        decision["records"].append(duplicate)

    result = _run(
        tmp_path,
        default_config,
        "CC/C=C/CC(=O)Nc1ccccc1",
        decision_schema="chem_workflow.codex_direct_decisions/v5",
        decision_mutator=repeated_product,
    )

    assert result.status is ModuleStatus.REVIEW_REQUIRED


def test_direct_delivery_global_authorization_still_requires_decision_pdf_hash_match(tmp_path: Path, default_config: dict):
    def wrong_pdf_hash(decision: dict) -> None:
        decision["source_pdf_sha256"] = "0" * 64

    result = _run(
        tmp_path,
        default_config,
        "CC/C=C/CC(=O)Nc1ccccc1",
        decision_mutator=wrong_pdf_hash,
        global_authorization=True,
    )

    assert result.status is ModuleStatus.FAILED
    issue = result.artifact["issues"][0]
    assert issue["code"] == "DIRECT_DELIVERY_NOT_AUTHORIZED"
    assert "does not match the supplied PDF" in issue["message"]


def test_direct_ocsr_accepts_explicit_user_authorized_all_documents_scope(tmp_path: Path):
    pdf_path = tmp_path / "unlisted.pdf"
    pdf_path.write_bytes(b"unlisted fixture PDF")
    policy_path = tmp_path / "release_policy.yaml"
    policy_path.write_text(
        "codex_direct_delivery_global_authorization:\n"
        "  override_id: fixture-all-documents\n"
        "  authorized_by_user: true\n"
        "  delivery_mode: CODEX_DIRECT_DELIVERY\n"
        "  scope: ALL_DOCUMENTS\n",
        encoding="utf-8",
    )

    authorization, source_hash = _authorize(
        document_id="unlisted-fixture",
        source_pdf=pdf_path,
        release_policy=policy_path,
    )

    assert authorization["override_id"] == "fixture-all-documents"
    assert authorization["scope"] == "ALL_DOCUMENTS"
    assert source_hash == hashlib.sha256(pdf_path.read_bytes()).hexdigest()


def test_direct_delivery_rejects_alpha_beta_enamide_when_template_requires_beta_gamma_spacing(tmp_path: Path, default_config: dict):
    result = _run(tmp_path, default_config, "CCC/C=CC(=O)Nc1ccccc1")

    assert result.status is ModuleStatus.FAILED
    issue = result.artifact["issues"][0]
    assert issue["code"] == "REACTION_AUDIT_FAILED"
    assert "expected minimum path 2 bonds but observed 1" in issue["message"]


def test_direct_delivery_allows_documented_ring_opening_when_element_inventory_is_conserved(tmp_path: Path, default_config: dict):
    assertion = {
        "assertion_id": "cyclic_alcohol_c_o_bond",
        "kind": "MIN_SHORTEST_PATH_BONDS",
        "anchor_smarts": "[O;H1]",
        "anchor_atom_index": 0,
        "target_smarts": "[C;R]",
        "target_atom_indices": [0],
        "expected_min_bond_distance": 1,
    }

    def configure_ring_opening(decision: dict) -> None:
        template = decision["template_audits"][0]
        template["reactant_core_smarts"] = "[C;R][O;H1]"
        template["required_topology_assertions"] = [assertion]
        record = decision["records"][0]
        record["reactant_smiles"] = ["OC1CCC1", "CCOC(=O)OC(=O)OCC"]
        record["product_smiles"] = "CCOC(=O)CCC(=O)c1ccc(OC)cc1"
        record["source_candidate_smiles"] = "*C(=O)CCC(=O)OCC"
        record["reactant_source_candidate_smiles"] = "*C1(O)CCC1"
        record["reaction_audit"] = {
            "audit_status": "CODEX_REACTION_AUDIT_PASS",
            "template_id": "table2-hydroarylation",
            "substrate_reactant_index": 0,
            "atom_conservation_rule": "SUBSTRATE_HEAVY_ATOMS_PRESERVED",
            "minimum_product_heavy_atom_delta": 6,
            "topology_assertions": [assertion],
            "graph_assertion": {
                "assertion_id": "ring-opening-substrate-exact-graph",
                "kind": "EXACT_REACTANT_COMPONENT",
                "expected_substrate_smiles": "OC1CCC1",
            },
            "condition_requirements": ["NiBr2·glyme", "25 °C", "18 h"],
            "codex_review_note": "Ring scission is documented; every substrate element is present in the product.",
        }

    result = _run(tmp_path, default_config, "OC1CCC1", decision_mutator=configure_ring_opening)

    assert result.status is ModuleStatus.SUCCESS


def test_direct_delivery_rejects_pre_template_audit_decision_contract(tmp_path: Path, default_config: dict):
    result = _run(
        tmp_path,
        default_config,
        "CC/C=C/CC(=O)Nc1ccccc1",
        decision_schema="chem_workflow.codex_direct_decisions/v1",
    )

    assert result.status is ModuleStatus.FAILED
    assert result.artifact["issues"][0]["code"] == "UNSUPPORTED_CODEX_DECISION_SCHEMA"


def test_rdkit_graph_assembly_prevents_ring_label_collision_in_phosphonium_substrate():
    neutral_product = "COc1ccc(P(c2ccccc2)c2ccccc2)cc1"
    graph_built = build_phosphonium_substrate_smiles(neutral_product, "c1ccccc1")
    legacy_string_splice = "COc1ccc([P+](c1ccccc1)(c2ccccc2)c2ccccc2)cc1"

    assert canonical_smiles(graph_built) == canonical_smiles(
        "COc1ccc([P+](c2ccccc2)(c3ccccc3)c4ccccc4)cc1"
    )
    assert canonical_smiles(legacy_string_splice) != canonical_smiles(graph_built)


def test_direct_delivery_rejects_sanitizable_ring_collision_against_asserted_phosphonium_graph(tmp_path: Path, default_config: dict):
    neutral_product = "COc1ccc(P(c2ccccc2)c2ccccc2)cc1"
    correct = build_phosphonium_substrate_smiles(neutral_product, "c1ccccc1")
    legacy_string_splice = "COc1ccc([P+](c1ccccc1)(c2ccccc2)c2ccccc2)cc1"

    def configure(decision: dict) -> None:
        _configure_phosphonium_record(decision, legacy_string_splice)

    success_dir = tmp_path / "success"
    success_dir.mkdir()
    result = _run(success_dir, default_config, correct, decision_mutator=configure)

    assert result.status is ModuleStatus.FAILED
    issue = result.artifact["issues"][0]
    assert issue["code"] == "REACTION_AUDIT_FAILED"
    assert "differs from its independently asserted reactant graph" in issue["message"]


def test_direct_delivery_accepts_graph_assembled_phosphonium_and_audits_vague_conditions(tmp_path: Path, default_config: dict):
    neutral_product = "COc1ccc(P(c2ccccc2)c2ccccc2)cc1"
    correct = build_phosphonium_substrate_smiles(neutral_product, "c1ccccc1")

    def configure(decision: dict) -> None:
        _configure_phosphonium_record(decision, correct)

    result = _run(tmp_path, default_config, correct, decision_mutator=configure)
    assert result.status is ModuleStatus.SUCCESS

    def vague_conditions(decision: dict) -> None:
        _configure_phosphonium_record(decision, correct)
        record = decision["records"][0]
        record["conditions"] = "Standard conditions in continuous flow"
        record["field_evidence"]["conditions"] = _evidence("Standard conditions in continuous flow")

    warning_dir = tmp_path / "warning"
    warning_dir.mkdir()
    warned = _run(warning_dir, default_config, correct, decision_mutator=vague_conditions)
    assert warned.status is ModuleStatus.SUCCESS
    records_path = Path(warned.artifact["data"]["records_jsonl"])
    output_record = json.loads(records_path.read_text(encoding="utf-8").splitlines()[0])
    assert output_record["condition_audit"]["status"] == "PARTIAL_OR_SOURCE_VISIBLE"
    assert output_record["condition_audit"]["warnings"][0]["code"] == "CONDITION_PLACEHOLDER_UNRESOLVED"


def test_direct_delivery_rejects_wrong_counterion_and_unasserted_borane_product(tmp_path: Path, default_config: dict):
    neutral_product = "COc1ccc(P(c2ccccc2)c2ccccc2)cc1"
    correct = build_phosphonium_substrate_smiles(neutral_product, "c1ccccc1")

    def wrong_counterion(decision: dict) -> None:
        _configure_phosphonium_record(decision, correct)
        decision["records"][0]["reactant_smiles"][1] = "[Br-]"

    ion_dir = tmp_path / "ion"
    ion_dir.mkdir()
    ion_result = _run(ion_dir, default_config, correct, decision_mutator=wrong_counterion)
    assert ion_result.status is ModuleStatus.FAILED
    assert "counterion graph differs" in ion_result.artifact["issues"][0]["message"]

    def unasserted_borane(decision: dict) -> None:
        _configure_phosphonium_record(decision, correct)
        decision["records"][0]["product_smiles"] = build_phosphine_borane_smiles(neutral_product)

    borane_dir = tmp_path / "borane"
    borane_dir.mkdir()
    borane_result = _run(borane_dir, default_config, correct, decision_mutator=unasserted_borane)
    assert borane_result.status is ModuleStatus.FAILED
    assert "P--BH3 adduct but graph assertion declares NONE" in borane_result.artifact["issues"][0]["message"]


def test_direct_delivery_blocks_declared_but_unencoded_p_stereochemistry(tmp_path: Path, default_config: dict):
    neutral_product = "COc1ccc(P(c2ccccc2)c2ccccc2)cc1"
    correct = build_phosphonium_substrate_smiles(neutral_product, "c1ccccc1")

    def missing_p_stereo(decision: dict) -> None:
        _configure_phosphonium_record(decision, correct)
        decision["records"][0]["stereo_status"] = "SOURCE_ASSIGNED_P_STEREOCHEMISTRY_NOT_ENCODED"

    result = _run(tmp_path, default_config, correct, decision_mutator=missing_p_stereo)
    assert result.status is ModuleStatus.FAILED
    assert "declares source-assigned P stereochemistry but does not encode it" in result.artifact["issues"][0]["message"]


def test_direct_delivery_blocks_non_stereogenic_phosphonium_p_tag(tmp_path: Path, default_config: dict):
    neutral_product = "COc1ccc(P(c2ccccc2)c2ccc(N(C)C)cc2)cc1"
    correct = build_phosphonium_substrate_smiles(neutral_product, "c1ccccc1")

    def non_stereogenic_reactant(decision: dict) -> None:
        _configure_phosphonium_record(decision, correct)
        decision["records"][0]["reactant_smiles"][0] = correct.replace("[P+]", "[P@+]")
        decision["records"][0]["reaction_audit"]["graph_assertion"]["expected_substrate_smiles"] = correct.replace("[P+]", "[P@+]")

    result = _run(tmp_path, default_config, correct, decision_mutator=non_stereogenic_reactant)
    assert result.status is ModuleStatus.FAILED
    assert "non-stereogenic P@/P@@ tag" in result.artifact["issues"][0]["message"]


def test_direct_delivery_flattens_field_level_conditions_and_preserves_conflicts(
    tmp_path: Path, default_config: dict
):
    def add_condition_details(decision: dict) -> None:
        record = decision["records"][0]
        source = {
            "source_ref": "main Scheme 2 caption",
            "source_image_sha256": IMAGE_SHA,
            "source_excerpt": "CPA5 (5 mol%), 2 (1.25 equiv), solvent (3 mL)",
        }
        si_source = {
            "source_ref": "SI section 4.1",
            "source_image_sha256": IMAGE_SHA,
            "source_excerpt": "2 (1.2 equiv)",
        }
        record["condition_details"] = {
            "bundle_version": "condition-details-1.0.0",
            "fields": {
                "catalyst": {
                    "value": "CPA5",
                    "status": "EXPLICIT",
                    "sources": [source],
                },
                "catalyst_loading_mol_percent": {
                    "value": "5",
                    "status": "EXPLICIT",
                    "sources": [source],
                },
                "solvent_volume_mL": {
                    "value": "3",
                    "status": "EXPLICIT",
                    "sources": [source],
                },
                "reactant_2_equiv": {
                    "value": "",
                    "status": "SOURCE_CONFLICT",
                    "observations": [
                        {"value": "1.25", "sources": [source]},
                        {"value": "1.2", "sources": [si_source]},
                    ],
                },
                "pressure": {
                    "value": "",
                    "status": "NOT_FOUND",
                    "sources": [],
                },
            },
            "raw_source_texts": [
                {"text": "CPA5 (5 mol%), 2 (1.25 equiv), solvent (3 mL)", "sources": [source]},
                {"text": "2 (1.2 equiv)", "sources": [si_source]},
            ],
        }

    result = _run(
        tmp_path,
        default_config,
        "CC/C=C/CC(=O)Nc1ccccc1",
        decision_mutator=add_condition_details,
    )

    assert result.status is ModuleStatus.SUCCESS
    with Path(result.artifact["data"]["csv_path"]).open(
        "r", encoding="utf-8-sig", newline=""
    ) as handle:
        row = next(csv.DictReader(handle))
    assert row["catalyst"] == "CPA5"
    assert row["catalyst_loading_mol_percent"] == "5"
    assert row["solvent_volume_mL"] == "3"
    assert row["reactant_2_equiv"] == ""
    assert row["pressure"] == ""
    assert row["condition_status"] == "SOURCE_CONFLICT"
    assert "1.25 [main Scheme 2 caption]" in row["condition_conflicts"]
    assert "1.2 [SI section 4.1]" in row["condition_conflicts"]
    statuses = json.loads(row["condition_field_statuses"])
    assert statuses["reactant_2_equiv"] == "SOURCE_CONFLICT"
    assert statuses["pressure"] == "NOT_FOUND"
    output_record = json.loads(
        Path(result.artifact["data"]["records_jsonl"])
        .read_text(encoding="utf-8")
        .splitlines()[0]
    )
    assert output_record["condition_details"]["fields"]["catalyst"]["status"] == "EXPLICIT"
    manifest = json.loads(
        Path(result.artifact["data"]["manifest_json"]).read_text(encoding="utf-8")
    )
    assert manifest["condition_field_summary"]["records_with_source_conflict"] == 1
    assert manifest["condition_field_summary"]["missing_fields_block_nonformal_row_output"] is False


def test_direct_delivery_merges_condition_layers_without_requiring_every_field(
    tmp_path: Path, default_config: dict
):
    def add_layered_conditions(decision: dict) -> None:
        source = {
            "source_ref": "main Scheme caption",
            "source_image_sha256": IMAGE_SHA,
            "source_excerpt": "NiBr2·glyme (5 mol%)",
        }
        decision["record_defaults"] = {
            "condition_details": {
                "fields": {
                    "catalyst": {
                        "value": "NiBr2·glyme",
                        "status": "EXPLICIT",
                        "sources": [source],
                    }
                }
            }
        }
        decision["source_catalog"] = {
            "table-2": {
                "condition_details": {
                    "fields": {
                        "solvent": {
                            "value": "DMA",
                            "status": "EXPLICIT",
                            "sources": [source],
                        }
                    }
                }
            }
        }
        decision["records"][0]["condition_details"] = {
            "fields": {
                "temperature_C": {
                    "value": "25",
                    "status": "EXPLICIT",
                    "sources": [source],
                }
            }
        }

    result = _run(
        tmp_path,
        default_config,
        "CC/C=C/CC(=O)Nc1ccccc1",
        decision_mutator=add_layered_conditions,
    )

    assert result.status is ModuleStatus.SUCCESS
    with Path(result.artifact["data"]["csv_path"]).open(
        "r", encoding="utf-8-sig", newline=""
    ) as handle:
        row = next(csv.DictReader(handle))
    assert row["catalyst"] == "NiBr2·glyme"
    assert row["solvent"] == "DMA"
    assert row["temperature_C"] == "25"
    assert row["pressure"] == ""
    assert row["condition_status"] == "PARTIAL_EVIDENCE"
