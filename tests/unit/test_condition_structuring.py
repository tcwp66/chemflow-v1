from __future__ import annotations

from pathlib import Path

from chem_workflow.config import load_config
from chem_workflow.io import atomic_write_json, sha256_value
from chem_workflow.modules.condition_structuring import (
    ConditionObservationImporter,
    ConditionObservationImportSettings,
    ConditionStructuringCompiler,
    ConditionStructuringSettings,
)
from chem_workflow.modules.codex_direct_delivery.exporter import (
    CodexDirectDeliveryExporter,
    CodexDirectDeliverySettings,
)
from chem_workflow.orchestration.checkpoint import run_external_stage
from chem_workflow.orchestration.run_context import RunContext
from chem_workflow.schemas.common import make_artifact
from chem_workflow.schemas.condition_structuring import (
    CONDITION_OBSERVATIONS_SCHEMA_NAME,
)
from chem_workflow.statuses.common import ModuleStatus


SOURCE_HASH = "a" * 64


def _selector(
    *,
    all_records: bool = False,
    reaction_ids: list[str] | None = None,
    product_labels: list[str] | None = None,
    figure_ids: list[str] | None = None,
    record_classes: list[str] | None = None,
) -> dict:
    return {
        "all_records": all_records,
        "reaction_ids": reaction_ids or [],
        "product_labels": product_labels or [],
        "figure_ids": figure_ids or [],
        "record_classes": record_classes or [],
    }


def _observation(
    observation_id: str,
    field: str,
    value: object,
    *,
    applies_to: dict,
    layer: str = "FIGURE_TEMPLATE",
    override: bool = False,
    source_ref: str | None = None,
) -> dict:
    return {
        "observation_id": observation_id,
        "field": field,
        "value": value,
        "evidence_status": "EXPLICIT",
        "layer": layer,
        "applies_to": applies_to,
        "excludes": _selector(),
        "applies_as_override": override,
        "sources": [
            {
                "source_ref": source_ref or observation_id,
                "source_excerpt": str(value),
                "source_image_sha256": SOURCE_HASH,
            }
        ],
        "raw_text": f"{field}: {value}",
        "note": "",
        "calculation": None,
    }


def _inventory_record(
    reaction_id: str,
    product_label: str,
    *,
    record_class: str = "MAIN_SCOPE_PRODUCT",
    figure_id: str = "scheme-2",
) -> dict:
    return {
        "reaction_id": reaction_id,
        "record_class": record_class,
        "source_figure_id": figure_id,
        "product_label": product_label,
        "scheme": "Scheme 2",
        "source_record_sha256": sha256_value(
            {"reaction_id": reaction_id, "product_label": product_label}
        ),
    }


def _run(
    tmp_path: Path,
    inventory: list[dict],
    observations: list[dict],
    *,
    run_id: str,
):
    data = {
        "document_id": "gao-2025",
        "contract_version": "condition-observations-1.0.0",
        "reaction_inventory_sha256": sha256_value(inventory),
        "reaction_inventory": inventory,
        "observations": observations,
        "release_authority": "NONE",
    }
    artifact = make_artifact(
        schema_name=CONDITION_OBSERVATIONS_SCHEMA_NAME,
        run_id=f"{run_id}-input",
        stage_id="semantic_condition_observer",
        status=ModuleStatus.SUCCESS,
        data=data,
        producer_module="semantic_condition_observer",
    )
    input_path = tmp_path / f"{run_id}-condition-observations.json"
    atomic_write_json(input_path, artifact)
    context = RunContext(
        run_id=run_id,
        run_dir=tmp_path / run_id,
        config=load_config(
            Path(__file__).resolve().parents[2] / "config" / "default.yaml"
        ),
    )
    return run_external_stage(
        context=context,
        module=ConditionStructuringCompiler(
            ConditionStructuringSettings(input_path)
        ),
        explicit_inputs={"--condition-observations": input_path},
    )


def test_scope_footnote_override_applies_to_all_three_declared_labels(tmp_path: Path):
    inventory = [
        _inventory_record("r-3nb", "3nb"),
        _inventory_record("r-3ob", "3ob"),
        _inventory_record("r-3pb", "3pb"),
        _inventory_record("r-3qb", "3qb"),
    ]
    observations = [
        _observation(
            "scheme-2-temperature",
            "temperature_C",
            24,
            applies_to=_selector(figure_ids=["scheme-2"]),
        ),
        _observation(
            "scheme-2-nitrile-footnote",
            "temperature_C",
            35,
            applies_to=_selector(
                figure_ids=["scheme-2"],
                product_labels=["3nb", "3ob", "3pb"],
            ),
            override=True,
            source_ref="Scheme 2 footnote: nitrile entries use 35 C",
        ),
    ]

    result = _run(
        tmp_path, inventory, observations, run_id="condition-footnote"
    )

    assert result.status is ModuleStatus.SUCCESS
    rows = {
        row["product_label"]: row for row in result.artifact["data"]["records"]
    }
    assert {
        label: row["condition_details"]["fields"]["temperature_C"]["value"]
        for label, row in rows.items()
    } == {"3nb": "35", "3ob": "35", "3pb": "35", "3qb": "24"}
    assert rows["3nb"]["condition_details"]["fields"]["temperature_C"][
        "override_history"
    ][0]["value"] == "24"


def test_main_and_si_disagreement_is_retained_as_source_conflict(tmp_path: Path):
    inventory = [_inventory_record("r-3aa", "3aa")]
    selector = _selector(reaction_ids=["r-3aa"])
    observations = [
        _observation(
            "main-reactant-2-equiv",
            "reactant_2_equiv",
            1.25,
            applies_to=selector,
            source_ref="main Scheme 2 caption",
        ),
        _observation(
            "si-reactant-2-equiv",
            "reactant_2_equiv",
            1.2,
            applies_to=selector,
            source_ref="SI general procedure",
        ),
    ]

    result = _run(tmp_path, inventory, observations, run_id="condition-conflict")

    assert result.status is ModuleStatus.REVIEW_REQUIRED
    field = result.artifact["data"]["records"][0]["condition_details"]["fields"][
        "reactant_2_equiv"
    ]
    assert field["status"] == "SOURCE_CONFLICT"
    assert field["value"] == ""
    assert {row["value"] for row in field["observations"]} == {"1.25", "1.2"}
    assert result.artifact["data"]["missing_conditions_block_nonformal_output"] is False


def test_optimization_records_are_separate_and_keep_results(tmp_path: Path):
    inventory = [
        _inventory_record("r-scope", "3aa"),
        _inventory_record(
            "opt-entry-1",
            "entry 1",
            record_class="OPTIMIZATION",
            figure_id="table-1",
        ),
    ]
    observations = [
        _observation(
            "opt-ligand",
            "ligand",
            "L1",
            applies_to=_selector(reaction_ids=["opt-entry-1"]),
            layer="OPTIMIZATION_ROW",
        ),
        _observation(
            "opt-conversion",
            "conversion",
            64,
            applies_to=_selector(reaction_ids=["opt-entry-1"]),
            layer="OPTIMIZATION_ROW",
        ),
        _observation(
            "opt-ee",
            "ee",
            38,
            applies_to=_selector(reaction_ids=["opt-entry-1"]),
            layer="OPTIMIZATION_ROW",
        ),
    ]

    result = _run(
        tmp_path, inventory, observations, run_id="condition-optimization"
    )

    assert result.status is ModuleStatus.SUCCESS
    assert [row["reaction_id"] for row in result.artifact["data"]["records"]] == [
        "r-scope"
    ]
    optimization = result.artifact["data"]["optimization_records"][0]
    assert optimization["condition_details"]["fields"]["ligand"]["value"] == "L1"
    assert optimization["result_details"]["fields"]["conversion"]["value"] == "64"
    assert optimization["result_details"]["fields"]["ee"]["value"] == "38"


def test_unknown_selector_target_never_suppresses_existing_record(tmp_path: Path):
    inventory = [_inventory_record("r-3aa", "3aa")]
    observations = [
        _observation(
            "bad-footnote-target",
            "temperature_C",
            35,
            applies_to=_selector(product_labels=["3zz"]),
            override=True,
        )
    ]

    result = _run(
        tmp_path, inventory, observations, run_id="condition-bad-selector"
    )

    assert result.status is ModuleStatus.REVIEW_REQUIRED
    assert len(result.artifact["data"]["records"]) == 1
    assert result.artifact["data"]["records"][0]["condition_details"]["fields"][
        "temperature_C"
    ]["status"] == "NOT_FOUND"
    assert {
        issue["code"] for issue in result.artifact["data"]["selector_issues"]
    } >= {"UNKNOWN_SELECTOR_TARGET", "SELECTOR_MATCHED_NO_RECORDS"}


def test_compiled_condition_layer_cannot_modify_structure_or_release_fields():
    raw_record = {
        "reaction_id": "r-3aa",
        "source_figure_id": "scheme-2",
        "reactant_smiles": ["O=C1CCCCC1=O"],
        "product_smiles": "N1CCCCC1=O",
        "stereo_status": "STEREOGENIC_UNASSIGNED",
        "formal_release": False,
    }
    decision = {
        "records": [raw_record],
        "record_defaults": {},
        "source_catalog": {},
    }
    compiled = {
        "r-3aa": {
            "condition_details": {
                "bundle_version": "condition-details-1.0.0",
                "fields": {
                    "temperature_C": {
                        "value": "35",
                        "status": "EXPLICIT",
                        "sources": [],
                    }
                },
                "raw_source_texts": [],
            },
            "result_details": {
                "bundle_version": "result-details-1.0.0",
                "overall_status": "PARTIAL_EVIDENCE",
                "fields": {},
            },
        }
    }

    materialized = CodexDirectDeliveryExporter._materialize_records(
        decision, compiled
    )[0]

    assert materialized["reactant_smiles"] == ["O=C1CCCCC1=O"]
    assert materialized["product_smiles"] == "N1CCCCC1=O"
    assert materialized["stereo_status"] == "STEREOGENIC_UNASSIGNED"
    assert materialized["formal_release"] is False
    assert materialized["condition_details"]["fields"]["temperature_C"]["value"] == "35"


def test_manifest_import_binds_pdf_and_record_hashes_for_exporter(tmp_path: Path):
    raw_record = {
        "reaction_id": "r-3aa",
        "source_figure_id": "scheme-2",
        "product_label": "3aa",
        "scheme": "Scheme 2",
        "reactant_smiles": ["O=C1CCCCC1=O"],
        "product_smiles": "N1CCCCC1=O",
        "formal_release": False,
    }
    decisions = {"document_id": "gao-2025", "records": [raw_record]}
    decisions_path = tmp_path / "decisions.json"
    atomic_write_json(decisions_path, decisions)
    source_pdf = tmp_path / "paper.pdf"
    source_pdf.write_bytes(b"%PDF-1.4 condition fixture")
    manifest = {
        "document_id": "gao-2025",
        "records": [
            {"reaction_id": "r-3aa", "record_class": "MAIN_SCOPE_PRODUCT"}
        ],
        "additional_records": [],
        "observations": [
            {
                **_observation(
                    "scheme-temperature",
                    "temperature_C",
                    24,
                    applies_to=_selector(figure_ids=["scheme-2"]),
                ),
                "sources": [
                    {
                        "source_ref": "main Scheme 2 caption",
                        "source_excerpt": "24 C",
                    }
                ],
            }
        ],
    }
    manifest_path = tmp_path / "manifest.json"
    atomic_write_json(manifest_path, manifest)
    config = load_config(
        Path(__file__).resolve().parents[2] / "config" / "default.yaml"
    )
    import_context = RunContext(
        "condition-import", tmp_path / "condition-import", config
    )
    imported = run_external_stage(
        context=import_context,
        module=ConditionObservationImporter(
            ConditionObservationImportSettings(
                manifest_path, decisions_path, source_pdf
            )
        ),
        explicit_inputs={
            "manifest": manifest_path,
            "reaction_records": decisions_path,
            "source_pdf": source_pdf,
        },
    )

    assert imported.status is ModuleStatus.SUCCESS
    imported_path = (
        import_context.artifact_dir
        / "semantic_condition_observer"
        / "condition_observations.artifact.json"
    )
    imported_source = imported.artifact["data"]["observations"][0]["sources"][0]
    assert len(imported_source["source_pdf_sha256"]) == 64
    assert imported.artifact["data"]["reaction_inventory"][0][
        "source_record_sha256"
    ] == sha256_value(raw_record)

    compile_context = RunContext(
        "condition-compile", tmp_path / "condition-compile", config
    )
    compiled = run_external_stage(
        context=compile_context,
        module=ConditionStructuringCompiler(
            ConditionStructuringSettings(imported_path)
        ),
        explicit_inputs={"condition_observations": imported_path},
    )
    assert compiled.status is ModuleStatus.SUCCESS
    compiled_path = (
        compile_context.artifact_dir
        / "condition_structuring"
        / "condition_structuring.artifact.json"
    )
    exporter = CodexDirectDeliveryExporter(
        CodexDirectDeliverySettings(
            decisions_path,
            source_pdf,
            tmp_path / "release-policy.yaml",
            compiled_path,
        )
    )
    loaded = exporter._load_compiled_conditions(decisions)
    assert loaded is not None
    assert loaded["r-3aa"]["condition_details"]["fields"]["temperature_C"][
        "value"
    ] == "24"
