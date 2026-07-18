from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Sequence

from chem_workflow.config import load_config
from chem_workflow.io import atomic_write_json, load_json
from chem_workflow.orchestration.cache_coordinator import CacheCoordinator
from chem_workflow.orchestration.checkpoint import run_external_stage
from chem_workflow.modules.document_parser import MinerUDocumentParser, MinerUSettings
from chem_workflow.modules.crop_qc import CropQcSettings, CropQualityGate
from chem_workflow.modules.multimodal_mapper import MultimodalMappingSettings, ReactionMultimodalMapper
from chem_workflow.modules.ocsr import DecimerImageTransformerAdapter, DualOcsrCandidateGenerator, MolScribeAdapter, OcsrSettings
from chem_workflow.modules.structure_resolver import ArbitrationSettings, JsonCommandRdkitComparator, StructureCandidateArbitrator
from chem_workflow.modules.structure_resolver.review import JsonDecisionFileBackrenderProvider, JsonDecisionFileReviewProvider
from chem_workflow.modules.semantic_parser import OpenChemIESemanticParser, SymbolDefinitionResolver, SymbolDefinitionSettings, TextSemanticSettings
from chem_workflow.modules.symbol_observer import SymbolObservationSettings, SymbolVisualObserver
from chem_workflow.modules.structure_segmenter import DecimerStructureSegmenter, SegmentationSettings
from chem_workflow.modules.topology_parser import OpenChemIEReactionTopologyParser, TopologySettings
from chem_workflow.modules.validator import JsonCommandRdkitValidationProvider, RdkitChemicalValidator, RdkitValidationSettings
from chem_workflow.modules.visual_reviewer import (
    FileReviewProtocolError,
    FileVisualReviewExporter,
    FileVisualReviewImporter,
    ImportedFileVisualReviewer,
    JsonCommandRdkitStructureRenderer,
    JsonCommandVisualReviewer,
    VisualStructureReviewer,
    VisualStructureReviewSettings,
)
from chem_workflow.modules.reaction_graph import ReactionGraphBuilder, ReactionGraphSettings
from chem_workflow.modules.exporter import AhoCsvExporter, AhoExportSettings
from chem_workflow.modules.release_gate import ReleasePreflight, ReleaseReadinessRunner
from chem_workflow.modules.entity_registry import EntityRegistry
from chem_workflow.mocks import create_mock_registry
from chem_workflow.orchestration.dependency_graph import DEPENDENCIES, STAGE_ORDER
from chem_workflow.orchestration.pipeline import Pipeline
from chem_workflow.orchestration.run_context import RunContext
from chem_workflow.orchestration.schema_audit import FrozenSchemaAuditor
from chem_workflow.orchestration.single_stage import run_single_stage
from chem_workflow.schemas import SCHEMA_REGISTRY
from chem_workflow.schemas.common import validate_artifact
from chem_workflow.statuses.common import ModuleStatus


def project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="chem-workflow", description="Schema-first reaction extraction scaffold")
    subparsers = parser.add_subparsers(dest="command", required=True)

    mock_run = subparsers.add_parser("mock-run", help="Run the deterministic mock pipeline")
    mock_run.add_argument("--config", type=Path, default=project_root() / "config" / "default.yaml")
    mock_run.add_argument("--output-root", type=Path, default=project_root() / "runs")
    mock_run.add_argument("--run-id", default=None)
    mock_run.add_argument("--force", action="store_true", help="Ignore reusable checkpoints")

    run_stage = subparsers.add_parser("run-stage", help="Run one mock stage from explicit dependency checkpoints")
    run_stage.add_argument("stage", choices=STAGE_ORDER)
    run_stage.add_argument("--config", type=Path, default=project_root() / "config" / "default.yaml")
    run_stage.add_argument("--run-dir", type=Path, required=True)
    run_stage.add_argument("--run-id", default=None)
    run_stage.add_argument("--force", action="store_true")

    subparsers.add_parser("show-stages", help="Print the fixed stage order and dependencies")

    cache_plan = subparsers.add_parser("cache-plan", help="Preview the fail-closed invalidation closure for declared changes")
    cache_plan.add_argument("--config", type=Path, default=project_root() / "config" / "default.yaml")
    cache_plan.add_argument("--change", action="append", required=True, help="Declared cache change key; repeat as needed")
    cache_plan.add_argument("--output", type=Path, default=None, help="Optional destination cache_invalidation_plan.json")

    validate = subparsers.add_parser("validate-artifact", help="Validate one checkpoint artifact envelope")
    validate.add_argument("path", type=Path)

    schema_audit = subparsers.add_parser(
        "schema-audit",
        help="Audit artifact envelopes against the frozen contract without modifying legacy JSON",
    )
    schema_audit.add_argument("--freeze", type=Path, default=project_root() / "config" / "schema_freeze.yaml")
    schema_audit.add_argument("--artifact", action="append", default=[], help="Logical binding NAME=PATH; repeat for each artifact")
    schema_audit.add_argument("--output", type=Path, required=True, help="Destination schema_audit.json")

    layout = subparsers.add_parser(
        "document-layout",
        help="Run only the MinerU document-layout adapter on explicit PDF pages",
    )
    layout.add_argument("--pdf", type=Path, required=True, help="Input PDF; no whole-document mode is provided")
    layout.add_argument("--pages", required=True, help="One-indexed comma-separated pages, for example: 1,2,5")
    layout.add_argument("--mineru-output", type=Path, default=None, help="Existing MinerU output directory; skips CLI invocation")
    layout.add_argument("--output-root", type=Path, default=project_root() / "runs")
    layout.add_argument("--run-id", default=None)
    layout.add_argument("--config", type=Path, default=project_root() / "config" / "default.yaml")
    layout.add_argument("--render-dpi", type=int, default=150)
    layout.add_argument("--mineru-executable", default="mineru")
    layout.add_argument("--mineru-backend", default="pipeline")
    layout.add_argument("--mineru-method", choices=("auto", "txt", "ocr"), default="auto")
    layout.add_argument(
        "--mineru-config",
        type=Path,
        default=None,
        help="Absolute MinerU tools JSON; passed as MINERU_TOOLS_CONFIG_JSON only to the MinerU subprocess",
    )
    layout.add_argument("--pdftoppm-executable", default="pdftoppm")
    layout.add_argument("--no-visualization", action="store_true")

    semantics = subparsers.add_parser(
        "chemical-semantics",
        help="Run the text-only OpenChemIE/rule semantic adapter on public document_layout.json",
    )
    semantics.add_argument("--document-layout", type=Path, required=True, help="Public document_layout.json only; MinerU private output is not accepted")
    semantics.add_argument("--output-root", type=Path, default=project_root() / "runs")
    semantics.add_argument("--run-id", default=None)
    semantics.add_argument("--config", type=Path, default=project_root() / "config" / "default.yaml")
    semantics.add_argument("--lexicon", type=Path, default=None, help="Controlled role lexicon YAML")
    semantics.add_argument("--openchemie-runner", type=Path, default=None, help="Optional pinned local JSON stdin/stdout text-candidate runner; never required for release")
    semantics.add_argument(
        "--openchemie-command",
        nargs=argparse.REMAINDER,
        default=(),
        help="Optional complete OpenChemIE runner command. It must be the final CLI option and receives JSON via stdin.",
    )

    topology = subparsers.add_parser(
        "reaction-topology",
        help="Run the candidate-only OpenChemIE image topology adapter on public document_layout.json",
    )
    topology.add_argument("--document-layout", type=Path, required=True, help="Public document_layout.json only")
    topology.add_argument("--output-root", type=Path, default=project_root() / "runs")
    topology.add_argument("--run-id", default=None)
    topology.add_argument("--config", type=Path, default=project_root() / "config" / "default.yaml")
    topology.add_argument("--openchemie-endpoint", default=None, help="Optional MolDetect-only local HTTP endpoint, for example http://127.0.0.1:18101")
    topology.add_argument(
        "--openchemie-command",
        nargs=argparse.REMAINDER,
        default=(),
        help="Optional topology candidate runner command. It must be the final CLI option and receives figure JSON via stdin.",
    )
    topology.add_argument("--no-visualization", action="store_true")

    mapping = subparsers.add_parser(
        "multimodal-mapping",
        help="Bind public chemical_semantics.json to public reaction_topology.json using explicit labels only",
    )
    mapping.add_argument("--chemical-semantics", type=Path, required=True)
    mapping.add_argument("--reaction-topology", type=Path, required=True)
    mapping.add_argument("--output-root", type=Path, default=project_root() / "runs")
    mapping.add_argument("--run-id", default=None)
    mapping.add_argument("--config", type=Path, default=project_root() / "config" / "default.yaml")

    segments = subparsers.add_parser(
        "structure-segments",
        help="Run DECIMER-Image-Segmentation on public Figure assets and archive crop candidates",
    )
    segments.add_argument("--document-layout", type=Path, required=True)
    segments.add_argument("--reaction-topology", type=Path, required=True)
    segments.add_argument("--multimodal-mapping", type=Path, required=True)
    segments.add_argument("--output-root", type=Path, default=project_root() / "runs")
    segments.add_argument("--run-id", default=None)
    segments.add_argument("--config", type=Path, default=project_root() / "config" / "default.yaml")
    segments.add_argument("--figures", default=None, help="Optional comma-separated Figure block IDs for a bounded re-run")
    segments.add_argument("--no-visualization", action="store_true")
    segments.add_argument(
        "--decimer-command",
        nargs=argparse.REMAINDER,
        default=(),
        help="Optional complete local DECIMER segmentation runner command. It must be the final CLI option and receives Figure JSON via stdin.",
    )

    crop_qc = subparsers.add_parser("crop-qc", help="Run deterministic crop quality gates over structure_segments.json")
    crop_qc.add_argument("--structure-segments", type=Path, required=True)
    crop_qc.add_argument("--output-root", type=Path, default=project_root() / "runs")
    crop_qc.add_argument("--run-id", default=None)
    crop_qc.add_argument("--config", type=Path, default=project_root() / "config" / "default.yaml")
    crop_qc.add_argument("--segments", default=None, help="Optional comma-separated segment IDs for a bounded re-run")

    ocsr = subparsers.add_parser(
        "ocsr-candidates",
        help="Generate raw MolScribe and DECIMER Image Transformer candidates from crop-QC-approved structure crops",
    )
    ocsr.add_argument("--structure-segments", type=Path, required=True, help="Public structure_segments.json only")
    ocsr.add_argument("--crop-qc", type=Path, required=True, help="Public crop_qc.json only")
    ocsr.add_argument("--output-root", type=Path, default=project_root() / "runs")
    ocsr.add_argument("--run-id", default=None)
    ocsr.add_argument("--config", type=Path, default=project_root() / "config" / "default.yaml")
    ocsr.add_argument("--segments", default=None, help="Optional comma-separated segment IDs for a bounded re-run")
    ocsr.add_argument("--molscribe-endpoint", default=None, help="Local MolScribe HTTP worker endpoint, for example http://127.0.0.1:18101")
    ocsr.add_argument("--decimer-endpoint", default=None, help="Local DECIMER Image Transformer HTTP worker endpoint, for example http://127.0.0.1:18102")
    ocsr.add_argument("--molscribe-command-json", default=None, help="JSON array for an optional one-shot MolScribe JSON stdin/stdout command")
    ocsr.add_argument("--decimer-command-json", default=None, help="JSON array for an optional one-shot DECIMER JSON stdin/stdout command")
    ocsr.add_argument("--molscribe-checkpoint", type=Path, default=None)
    ocsr.add_argument("--decimer-checkpoint", type=Path, default=None)
    ocsr.add_argument("--molscribe-version", default=None)
    ocsr.add_argument("--decimer-version", default=None)
    ocsr.add_argument("--molscribe-variants", default="RGB,GRAY,DENOISE")
    ocsr.add_argument("--decimer-variants", default="RGB")
    ocsr.add_argument("--model-timeout", type=int, default=180)
    ocsr.add_argument("--retries", type=int, choices=(0, 1), default=1)
    ocsr.add_argument("--max-workers", type=int, default=1)
    ocsr.add_argument("--no-model-parallel", action="store_true")

    observation = subparsers.add_parser(
        "symbol-observations",
        help="Run local OCR plus deterministic image geometry and write public symbol_observations.json",
    )
    observation.add_argument("--structure-segments", type=Path, required=True)
    observation.add_argument("--ocr-command-json", default=None, help="JSON array for a local OCR JSON stdin/stdout runner; it must emit words/bboxes/confidence only")
    observation.add_argument("--ocr-timeout", type=int, default=60)
    observation.add_argument("--endpoint-threshold-px", type=float, default=12.0)
    observation.add_argument("--endpoint-uniqueness-margin-px", type=float, default=4.0)
    observation.add_argument("--segments", default=None, help="Optional comma-separated segment IDs for a bounded visual run")
    observation.add_argument("--no-evidence-images", action="store_true")
    observation.add_argument("--output-root", type=Path, default=project_root() / "runs")
    observation.add_argument("--run-id", default=None)
    observation.add_argument("--config", type=Path, default=project_root() / "config" / "default.yaml")

    symbols = subparsers.add_parser(
        "symbol-definitions",
        help="Bind text-defined chemical symbols to structure observations without modifying OCSR SMILES",
    )
    symbols.add_argument("--chemical-semantics", type=Path, required=True)
    symbols.add_argument("--structure-segments", type=Path, required=True)
    symbols.add_argument("--ocsr-candidates", type=Path, required=True)
    symbols.add_argument("--symbol-observations", type=Path, default=None, help="Optional deterministic OCR/geometry observation JSON; raw images alone are never guessed")
    symbols.add_argument("--output-root", type=Path, default=project_root() / "runs")
    symbols.add_argument("--run-id", default=None)
    symbols.add_argument("--config", type=Path, default=project_root() / "config" / "default.yaml")

    arbitration = subparsers.add_parser(
        "structure-arbitrate",
        help="Compare OCSR candidates with fixed RDKit and create non-releasing AI/backrender review packages",
    )
    arbitration.add_argument("--crop-qc", type=Path, required=True)
    arbitration.add_argument("--structure-segments", type=Path, required=True)
    arbitration.add_argument("--ocsr-candidates", type=Path, required=True)
    arbitration.add_argument("--reaction-topology", type=Path, required=True)
    arbitration.add_argument("--multimodal-mapping", type=Path, required=True)
    arbitration.add_argument("--symbol-definitions", type=Path, default=None, help="Optional public symbol_definitions.json; unresolved symbol evidence blocks formal release")
    arbitration.add_argument("--symbol-observations", type=Path, default=None, help="Optional public symbol_observations.json; raw visual ambiguity directly blocks formal release")
    arbitration.add_argument("--output-root", type=Path, default=project_root() / "runs")
    arbitration.add_argument("--run-id", default=None)
    arbitration.add_argument("--config", type=Path, default=project_root() / "config" / "default.yaml")
    arbitration.add_argument("--segments", default=None, help="Optional comma-separated segment IDs for a bounded arbitration run")
    arbitration.add_argument("--rdkit-python", type=Path, default=None, help="Pinned Python executable that imports RDKit")
    arbitration.add_argument("--rdkit-command-json", default=None, help="Optional JSON array for a pinned RDKit JSON stdin/stdout runner")
    arbitration.add_argument("--rdkit-timeout", type=int, default=60)
    arbitration.add_argument("--ai-review-decisions", type=Path, default=None, help="External Codex review decision JSON; selections remain non-releasing")
    arbitration.add_argument("--backrender-review-decisions", type=Path, default=None, help="Independent second-review JSON with mandatory check table")
    arbitration.add_argument("--no-review-images", action="store_true")

    validation = subparsers.add_parser(
        "rdkit-validate",
        help="Validate arbitration-selected structures and topology-bound reactions with a pinned RDKit runtime",
    )
    validation.add_argument("--resolved-structures", type=Path, required=True, help="Public resolved_structures.json from structure-arbitrate")
    validation.add_argument("--reaction-topology", type=Path, required=True)
    validation.add_argument("--multimodal-mapping", type=Path, required=True)
    validation.add_argument("--chemical-semantics", type=Path, required=True)
    validation.add_argument("--symbol-definitions", type=Path, default=None)
    validation.add_argument("--rdkit-python", type=Path, default=None, help="Pinned Python executable that imports RDKit")
    validation.add_argument("--rdkit-command-json", default=None, help="Optional JSON stdin/stdout command for the pinned RDKit validation worker")
    validation.add_argument("--rdkit-timeout", type=int, default=60)
    validation.add_argument("--mcs-timeout", type=int, default=None, help="Override config rdkit_validation.mcs_timeout_seconds")
    validation.add_argument("--minimum-mapped-atom-fraction", type=float, default=None, help="Override config rdkit_validation.minimum_mapped_atom_fraction")
    validation.add_argument("--structures", default=None, help="Optional comma-separated structure IDs")
    validation.add_argument("--reactions", default=None, help="Optional comma-separated reaction IDs")
    validation.add_argument("--no-inchi", action="store_true")
    validation.add_argument("--no-resume", action="store_true")
    validation.add_argument("--force", action="store_true")
    validation.add_argument("--output-root", type=Path, default=project_root() / "runs")
    validation.add_argument("--run-id", default=None)
    validation.add_argument("--config", type=Path, default=project_root() / "config" / "default.yaml")

    visual_review = subparsers.add_parser(
        "visual-structure-review",
        help="Run a blinded final visual gate over RDKit-validated graph candidates",
    )
    visual_review.add_argument("--validated-structures", type=Path, required=True, help="Public validated_structures.json from rdkit-validate")
    visual_review.add_argument("--resolved-structures", type=Path, required=True, help="Public resolved_structures.json from structure-arbitrate")
    visual_review.add_argument("--structure-segments", type=Path, required=True)
    visual_review.add_argument("--crop-qc", type=Path, required=True)
    visual_review.add_argument("--symbol-definitions", type=Path, default=None)
    visual_review.add_argument("--rdkit-python", type=Path, default=None, help="Pinned Python executable used solely for RDKit 2D rendering")
    visual_review.add_argument("--rdkit-render-command-json", default=None, help="Optional JSON stdin/stdout command for the pinned RDKit render worker")
    visual_review.add_argument("--visual-review-command-json", default=None, help="JSON array for an independent multimodal reviewer; it receives a blinded review bundle only")
    visual_review.add_argument("--file-review-receipt", type=Path, default=None, help="Accepted file-review receipt from visual-review-import; it is hash-bound to the blinded bundle")
    visual_review.add_argument("--rdkit-timeout", type=int, default=60)
    visual_review.add_argument("--review-timeout", type=int, default=180)
    visual_review.add_argument("--structures", default=None, help="Optional comma-separated structure IDs")
    visual_review.add_argument("--output-root", type=Path, default=project_root() / "runs")
    visual_review.add_argument("--run-id", default=None)
    visual_review.add_argument("--config", type=Path, default=project_root() / "config" / "default.yaml")

    review_export = subparsers.add_parser(
        "visual-review-export",
        help="Create a portable, blinded file package for an independent multimodal visual reviewer",
    )
    review_export.add_argument("--review-bundle", type=Path, required=True, help="Blinded bundle produced by visual-structure-review")
    review_export.add_argument("--package-root", type=Path, required=True, help="New package directory is created below this root")

    review_import = subparsers.add_parser(
        "visual-review-import",
        help="Validate one observation-only visual-review response and create a hash-bound receipt",
    )
    review_import.add_argument("--package-dir", type=Path, required=True, help="Package created by visual-review-export")
    review_import.add_argument("--response", type=Path, required=True, help="Completed reviewer response JSON")
    review_import.add_argument("--receipt", type=Path, required=True, help="New accepted receipt JSON destination")
    review_import.add_argument("--registry", type=Path, required=True, help="Persistent import registry; prevents duplicate/import-substitution")

    graph = subparsers.add_parser(
        "reaction-graph",
        help="Build the evidence-gated bipartite Reaction Graph; this command never exports CSV",
    )
    graph.add_argument("--validated-structures", type=Path, required=True)
    graph.add_argument("--validated-reactions", type=Path, required=True)
    graph.add_argument("--visual-reviews", type=Path, required=True)
    graph.add_argument("--resolved-structures", type=Path, required=True)
    graph.add_argument("--reaction-topology", type=Path, required=True)
    graph.add_argument("--multimodal-mapping", type=Path, required=True)
    graph.add_argument("--chemical-semantics", type=Path, required=True)
    graph.add_argument("--symbol-definitions", type=Path, default=None)
    graph.add_argument("--reactions", default=None, help="Optional comma-separated validated reaction IDs")
    graph.add_argument("--no-resume", action="store_true", help="Ignore a matching graph-build checkpoint in the same run directory")
    graph.add_argument("--force", action="store_true", help="Rebuild despite a matching graph-build checkpoint")
    graph.add_argument("--output-root", "--output-dir", dest="output_root", type=Path, default=project_root() / "runs")
    graph.add_argument("--run-id", default=None)
    graph.add_argument("--config", type=Path, default=project_root() / "config" / "default.yaml")

    aho = subparsers.add_parser(
        "aho-export",
        help="Deterministically export only READY_FOR_EXPORT Reaction Graph records to the AHO CSV contract",
    )
    aho.add_argument("--reaction-graph", type=Path, required=True, help="Public reaction_graph.json only")
    aho.add_argument("--graph-build-report", type=Path, required=True)
    aho.add_argument("--graph-review-queue", type=Path, required=True)
    aho.add_argument("--reference-csv", type=Path, required=True, help="Reference AHO CSV used only for an exact header contract check")
    aho.add_argument("--export-optimization", action="store_true")
    aho.add_argument("--export-control-experiment", action="store_true")
    aho.add_argument("--allow-reagent-as-additive", action="store_true")
    aho.add_argument("--no-resume", action="store_true")
    aho.add_argument("--force", action="store_true")
    aho.add_argument("--output-root", "--output-dir", dest="output_root", type=Path, default=project_root() / "runs")
    aho.add_argument("--run-id", default=None)
    aho.add_argument("--config", type=Path, default=project_root() / "config" / "default.yaml")

    preflight = subparsers.add_parser("preflight", help="Strict release preflight; never substitutes mocks, fixtures, or fallback models")
    preflight.add_argument("--config", type=Path, required=True, help="Release-gate YAML with runtime/model paths")
    preflight.add_argument("--input", type=Path, required=True, help="Candidate real-paper PDF or SI PDF")
    preflight.add_argument("--output-root", type=Path, default=project_root() / "runs")
    preflight.add_argument("--run-id", default=None)

    readiness = subparsers.add_parser("test-readiness", help="Freeze contracts and produce the formal-test readiness report without extracting chemistry")
    readiness.add_argument("--config", type=Path, required=True)
    readiness.add_argument("--input", type=Path, required=True)
    readiness.add_argument("--artifact", action="append", default=[], metavar="NAME=PATH", help="Public artifact to schema-check; repeat for every frozen artifact")
    readiness.add_argument("--output-root", type=Path, default=project_root() / "runs")
    readiness.add_argument("--run-id", default=None)

    entities = subparsers.add_parser("entity-registry-validate", help="Validate name-only and DOI-bound ligand/catalyst registries without generating structures")
    entities.add_argument("--config", type=Path, default=project_root() / "config" / "entity_registry.yaml")
    entities.add_argument("--output-root", type=Path, default=project_root() / "runs")
    entities.add_argument("--run-id", default=None)

    entity_lookup = subparsers.add_parser("entity-registry-lookup", help="Exact DOI-bound entity lookup; no binding means no SMILES")
    entity_lookup.add_argument("--config", type=Path, default=project_root() / "config" / "entity_registry.yaml")
    entity_lookup.add_argument("--name", required=True)
    entity_lookup.add_argument("--doi", required=True)
    entity_lookup.add_argument("--entity-type", choices=("LIGAND", "CATALYST"), default=None)
    return parser


def command_mock_run(args: argparse.Namespace) -> int:
    config = load_config(args.config.resolve())
    run_id = args.run_id or datetime.now(UTC).strftime("mock-%Y%m%dT%H%M%SZ")
    context = RunContext(run_id=run_id, run_dir=(args.output_root / run_id).resolve(), config=config)
    run = Pipeline(create_mock_registry()).run(context, force=args.force)
    summary = {
        "run_id": run_id,
        "run_dir": str(context.run_dir),
        "status": run.status.value,
        "stages": {stage_id: result.status.value for stage_id, result in run.results.items()},
        "delivery": run.results["exporter"].artifact["data"],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 1 if run.status in {ModuleStatus.FAILED, ModuleStatus.BLOCKED_DEPENDENCY} else 0


def command_show_stages() -> int:
    rows = [{"index": index, "stage": stage, "dependencies": list(DEPENDENCIES[stage])} for index, stage in enumerate(STAGE_ORDER, 1)]
    print(json.dumps(rows, ensure_ascii=False, indent=2))
    return 0


def command_cache_plan(args: argparse.Namespace) -> int:
    coordinator = CacheCoordinator(config=load_config(args.config.resolve()))
    plan = coordinator.invalidation_plan(args.change)
    report = {"plan": plan, "verification": coordinator.verification_report()}
    if args.output is not None:
        atomic_write_json(args.output.resolve(), report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if plan["passed"] and report["verification"]["pass"] else 1


def command_run_stage(args: argparse.Namespace) -> int:
    config = load_config(args.config.resolve())
    run_dir = args.run_dir.resolve()
    run_id = args.run_id or run_dir.name
    context = RunContext(run_id=run_id, run_dir=run_dir, config=config)
    result = run_single_stage(
        context=context,
        registry=create_mock_registry(),
        stage_id=args.stage,
        force=args.force,
    )
    print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
    return 1 if result.status in {ModuleStatus.FAILED, ModuleStatus.BLOCKED_DEPENDENCY} else 0


def command_validate_artifact(path: Path) -> int:
    value = load_json(path)
    artifact = value.get("artifact", value)
    schema_name = artifact.get("schema_name")
    if schema_name not in SCHEMA_REGISTRY:
        raise SystemExit(f"Unknown schema_name: {schema_name}")
    validate_artifact(artifact, SCHEMA_REGISTRY[schema_name])
    print(json.dumps({"status": "VALID", "schema_name": schema_name, "path": str(path.resolve())}, ensure_ascii=False))
    return 0


def _parse_pages(value: str) -> tuple[int, ...]:
    try:
        pages = tuple(sorted({int(piece.strip()) for piece in value.split(",") if piece.strip()}))
    except ValueError as exc:
        raise SystemExit("--pages must be a comma-separated list of positive integers.") from exc
    if not pages or any(page < 1 for page in pages):
        raise SystemExit("--pages must contain one or more positive page numbers.")
    return pages


def _parse_identifiers(value: str | None) -> tuple[str, ...]:
    return tuple(sorted({item.strip() for item in (value or "").split(",") if item.strip()}))


def _parse_command_json(value: str | None, flag: str) -> tuple[str, ...]:
    if value is None:
        return ()
    try:
        command = json.loads(value)
    except json.JSONDecodeError as exc:
        raise SystemExit(f"{flag} must be a JSON array of command tokens.") from exc
    if not isinstance(command, list) or not command or any(not isinstance(item, str) or not item for item in command):
        raise SystemExit(f"{flag} must be a non-empty JSON array of strings.")
    return tuple(command)


def command_document_layout(args: argparse.Namespace) -> int:
    config = load_config(args.config.resolve())
    run_id = args.run_id or datetime.now(UTC).strftime("document-layout-%Y%m%dT%H%M%SZ")
    context = RunContext(run_id=run_id, run_dir=(args.output_root / run_id).resolve(), config=config)
    settings = MinerUSettings(
        pdf_path=args.pdf,
        raw_output_path=args.mineru_output,
        page_numbers=_parse_pages(args.pages),
        render_dpi=args.render_dpi,
        mineru_executable=args.mineru_executable,
        mineru_backend=args.mineru_backend,
        mineru_method=args.mineru_method,
        mineru_config_path=args.mineru_config,
        pdftoppm_executable=args.pdftoppm_executable,
        render_visualization=not args.no_visualization,
    )
    result = run_external_stage(
        context=context,
        module=MinerUDocumentParser(settings),
        explicit_inputs={"pdf": args.pdf, "mineru_output": args.mineru_output or ""},
    )
    print(
        json.dumps(
            {
                "run_id": run_id,
                "run_dir": str(context.run_dir),
                "status": result.status.value,
                "layout_json_path": result.artifact["data"]["layout_json_path"],
                "issues": result.artifact["issues"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 1 if result.status in {ModuleStatus.FAILED, ModuleStatus.BLOCKED_DEPENDENCY} else 0


def command_chemical_semantics(args: argparse.Namespace) -> int:
    layout_path = args.document_layout.resolve()
    if not layout_path.is_file():
        raise SystemExit(f"--document-layout does not exist: {layout_path}")
    config = load_config(args.config.resolve())
    run_id = args.run_id or datetime.now(UTC).strftime("chemical-semantics-%Y%m%dT%H%M%SZ")
    context = RunContext(run_id=run_id, run_dir=(args.output_root / run_id).resolve(), config=config)
    if args.openchemie_runner is not None and args.openchemie_command:
        raise SystemExit("Use either --openchemie-runner or --openchemie-command, not both.")
    command = tuple(args.openchemie_command) or ((str(args.openchemie_runner.resolve()),) if args.openchemie_runner is not None else ())
    module = OpenChemIESemanticParser(
        TextSemanticSettings(
            document_layout_path=layout_path,
            lexicon_path=args.lexicon,
            openchemie_command=command,
        )
    )
    result = run_external_stage(context=context, module=module, explicit_inputs={"document_layout": layout_path})
    print(
        json.dumps(
            {
                "run_id": run_id,
                "run_dir": str(context.run_dir),
                "status": result.status.value,
                "chemical_semantics_path": result.artifact["data"]["semantic_output_path"],
                "status_summary": result.artifact["data"]["status_summary"],
                "issues": result.artifact["issues"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 1 if result.status in {ModuleStatus.FAILED, ModuleStatus.BLOCKED_DEPENDENCY} else 0


def command_reaction_topology(args: argparse.Namespace) -> int:
    layout_path = args.document_layout.resolve()
    if not layout_path.is_file():
        raise SystemExit(f"--document-layout does not exist: {layout_path}")
    if args.openchemie_endpoint and args.openchemie_command:
        raise SystemExit("Use either --openchemie-endpoint or --openchemie-command, not both.")
    config = load_config(args.config.resolve())
    run_id = args.run_id or datetime.now(UTC).strftime("reaction-topology-%Y%m%dT%H%M%SZ")
    context = RunContext(run_id=run_id, run_dir=(args.output_root / run_id).resolve(), config=config)
    module = OpenChemIEReactionTopologyParser(
        TopologySettings(
            document_layout_path=layout_path,
            openchemie_command=tuple(args.openchemie_command),
            openchemie_endpoint=args.openchemie_endpoint,
            render_visualization=not args.no_visualization,
        )
    )
    result = run_external_stage(context=context, module=module, explicit_inputs={"document_layout": layout_path})
    print(
        json.dumps(
            {
                "run_id": run_id,
                "run_dir": str(context.run_dir),
                "status": result.status.value,
                "reaction_topology_path": result.artifact["data"]["topology_output_path"],
                "status_summary": result.artifact["data"]["status_summary"],
                "issues": result.artifact["issues"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 1 if result.status in {ModuleStatus.FAILED, ModuleStatus.BLOCKED_DEPENDENCY} else 0


def command_multimodal_mapping(args: argparse.Namespace) -> int:
    semantics_path = args.chemical_semantics.resolve()
    topology_path = args.reaction_topology.resolve()
    for flag, path in (("--chemical-semantics", semantics_path), ("--reaction-topology", topology_path)):
        if not path.is_file():
            raise SystemExit(f"{flag} does not exist: {path}")
    config = load_config(args.config.resolve())
    run_id = args.run_id or datetime.now(UTC).strftime("multimodal-mapping-%Y%m%dT%H%M%SZ")
    context = RunContext(run_id=run_id, run_dir=(args.output_root / run_id).resolve(), config=config)
    module = ReactionMultimodalMapper(
        MultimodalMappingSettings(chemical_semantics_path=semantics_path, reaction_topology_path=topology_path)
    )
    result = run_external_stage(context=context, module=module, explicit_inputs={"chemical_semantics": semantics_path, "reaction_topology": topology_path})
    print(
        json.dumps(
            {
                "run_id": run_id,
                "run_dir": str(context.run_dir),
                "status": result.status.value,
                "multimodal_mapping_path": result.artifact["data"]["mapping_output_path"],
                "status_summary": result.artifact["data"]["status_summary"],
                "issues": result.artifact["issues"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 1 if result.status in {ModuleStatus.FAILED, ModuleStatus.BLOCKED_DEPENDENCY} else 0


def command_structure_segments(args: argparse.Namespace) -> int:
    layout_path = args.document_layout.resolve()
    topology_path = args.reaction_topology.resolve()
    mapping_path = args.multimodal_mapping.resolve()
    for flag, path in (("--document-layout", layout_path), ("--reaction-topology", topology_path), ("--multimodal-mapping", mapping_path)):
        if not path.is_file():
            raise SystemExit(f"{flag} does not exist: {path}")
    config = load_config(args.config.resolve())
    run_id = args.run_id or datetime.now(UTC).strftime("structure-segments-%Y%m%dT%H%M%SZ")
    context = RunContext(run_id=run_id, run_dir=(args.output_root / run_id).resolve(), config=config)
    module = DecimerStructureSegmenter(
        SegmentationSettings(
            document_layout_path=layout_path,
            reaction_topology_path=topology_path,
            multimodal_mapping_path=mapping_path,
            decimer_command=tuple(args.decimer_command),
            render_visualization=not args.no_visualization,
            figure_ids=_parse_identifiers(args.figures),
        )
    )
    result = run_external_stage(context=context, module=module, explicit_inputs={"document_layout": layout_path, "reaction_topology": topology_path, "multimodal_mapping": mapping_path})
    print(json.dumps({"run_id": run_id, "run_dir": str(context.run_dir), "status": result.status.value, "structure_segments_path": result.artifact["data"]["segment_output_path"], "status_summary": result.artifact["data"]["status_summary"], "issues": result.artifact["issues"]}, ensure_ascii=False, indent=2))
    return 1 if result.status in {ModuleStatus.FAILED, ModuleStatus.BLOCKED_DEPENDENCY} else 0


def command_crop_qc(args: argparse.Namespace) -> int:
    segments_path = args.structure_segments.resolve()
    if not segments_path.is_file():
        raise SystemExit(f"--structure-segments does not exist: {segments_path}")
    config = load_config(args.config.resolve())
    run_id = args.run_id or datetime.now(UTC).strftime("crop-qc-%Y%m%dT%H%M%SZ")
    context = RunContext(run_id=run_id, run_dir=(args.output_root / run_id).resolve(), config=config)
    result = run_external_stage(
        context=context,
        module=CropQualityGate(CropQcSettings(structure_segments_path=segments_path, segment_ids=_parse_identifiers(args.segments))),
        explicit_inputs={"structure_segments": segments_path},
    )
    print(json.dumps({"run_id": run_id, "run_dir": str(context.run_dir), "status": result.status.value, "crop_qc_path": result.artifact["data"]["qc_output_path"], "status_summary": result.artifact["data"]["status_summary"], "issues": result.artifact["issues"]}, ensure_ascii=False, indent=2))
    return 1 if result.status in {ModuleStatus.FAILED, ModuleStatus.BLOCKED_DEPENDENCY} else 0


def command_ocsr_candidates(args: argparse.Namespace) -> int:
    segments_path = args.structure_segments.resolve()
    crop_qc_path = args.crop_qc.resolve()
    for flag, path in (("--structure-segments", segments_path), ("--crop-qc", crop_qc_path)):
        if not path.is_file():
            raise SystemExit(f"{flag} does not exist: {path}")
    config = load_config(args.config.resolve())
    run_id = args.run_id or datetime.now(UTC).strftime("ocsr-candidates-%Y%m%dT%H%M%SZ")
    context = RunContext(run_id=run_id, run_dir=(args.output_root / run_id).resolve(), config=config)
    molscribe = MolScribeAdapter(
        endpoint=args.molscribe_endpoint,
        command=_parse_command_json(args.molscribe_command_json, "--molscribe-command-json"),
        timeout_seconds=args.model_timeout,
        model_version=args.molscribe_version,
        checkpoint_path=args.molscribe_checkpoint,
    )
    decimer = DecimerImageTransformerAdapter(
        endpoint=args.decimer_endpoint,
        command=_parse_command_json(args.decimer_command_json, "--decimer-command-json"),
        timeout_seconds=args.model_timeout,
        model_version=args.decimer_version,
        checkpoint_path=args.decimer_checkpoint,
    )
    module = DualOcsrCandidateGenerator(
        OcsrSettings(
            structure_segments_path=segments_path,
            crop_qc_path=crop_qc_path,
            segment_ids=_parse_identifiers(args.segments),
            molscribe_variants=_parse_identifiers(args.molscribe_variants),
            decimer_variants=_parse_identifiers(args.decimer_variants),
            max_segment_workers=args.max_workers,
            parallel_models=not args.no_model_parallel,
            model_timeout_seconds=args.model_timeout,
            retry_count=args.retries,
        ),
        molscribe_adapter=molscribe,
        decimer_adapter=decimer,
    )
    result = run_external_stage(context=context, module=module, explicit_inputs={"structure_segments": segments_path, "crop_qc": crop_qc_path})
    print(json.dumps({"run_id": run_id, "run_dir": str(context.run_dir), "status": result.status.value, "ocsr_candidates_path": result.artifact["data"]["ocsr_output_path"], "status_summary": result.artifact["data"]["status_summary"], "issues": result.artifact["issues"]}, ensure_ascii=False, indent=2))
    return 1 if result.status in {ModuleStatus.FAILED, ModuleStatus.BLOCKED_DEPENDENCY} else 0


def command_symbol_observations(args: argparse.Namespace) -> int:
    segments_path = args.structure_segments.resolve()
    if not segments_path.is_file():
        raise SystemExit(f"--structure-segments does not exist: {segments_path}")
    config = load_config(args.config.resolve())
    run_id = args.run_id or datetime.now(UTC).strftime("symbol-observations-%Y%m%dT%H%M%SZ")
    context = RunContext(run_id=run_id, run_dir=(args.output_root / run_id).resolve(), config=config)
    module = SymbolVisualObserver(
        SymbolObservationSettings(
            structure_segments_path=segments_path,
            ocr_command=_parse_command_json(args.ocr_command_json, "--ocr-command-json") if args.ocr_command_json else (),
            ocr_timeout_seconds=args.ocr_timeout,
            endpoint_threshold_px=args.endpoint_threshold_px,
            endpoint_uniqueness_margin_px=args.endpoint_uniqueness_margin_px,
            render_evidence_images=not args.no_evidence_images,
            segment_ids=_parse_identifiers(args.segments),
        )
    )
    result = run_external_stage(context=context, module=module, explicit_inputs={"structure_segments": segments_path})
    print(json.dumps({"run_id": run_id, "run_dir": str(context.run_dir), "status": result.status.value, "symbol_observations_path": str(context.artifact_dir / "symbol_observer" / "symbol_observations.json"), "status_summary": result.artifact["data"]["status_summary"], "issues": result.artifact["issues"]}, ensure_ascii=False, indent=2))
    return 1 if result.status in {ModuleStatus.FAILED, ModuleStatus.BLOCKED_DEPENDENCY} else 0


def command_symbol_definitions(args: argparse.Namespace) -> int:
    paths = {
        "--chemical-semantics": args.chemical_semantics.resolve(),
        "--structure-segments": args.structure_segments.resolve(),
        "--ocsr-candidates": args.ocsr_candidates.resolve(),
    }
    if args.symbol_observations is not None:
        paths["--symbol-observations"] = args.symbol_observations.resolve()
    for flag, path in paths.items():
        if not path.is_file():
            raise SystemExit(f"{flag} does not exist: {path}")
    config = load_config(args.config.resolve())
    run_id = args.run_id or datetime.now(UTC).strftime("symbol-definitions-%Y%m%dT%H%M%SZ")
    context = RunContext(run_id=run_id, run_dir=(args.output_root / run_id).resolve(), config=config)
    module = SymbolDefinitionResolver(
        SymbolDefinitionSettings(
            chemical_semantics_path=paths["--chemical-semantics"],
            structure_segments_path=paths["--structure-segments"],
            ocsr_candidates_path=paths["--ocsr-candidates"],
            symbol_observations_path=paths.get("--symbol-observations"),
        )
    )
    result = run_external_stage(context=context, module=module, explicit_inputs=paths)
    print(json.dumps({"run_id": run_id, "run_dir": str(context.run_dir), "status": result.status.value, "symbol_definitions_path": str(context.artifact_dir / "symbol_definition_resolver" / "symbol_definitions.json"), "status_summary": result.artifact["data"]["status_summary"], "issues": result.artifact["issues"]}, ensure_ascii=False, indent=2))
    return 1 if result.status in {ModuleStatus.FAILED, ModuleStatus.BLOCKED_DEPENDENCY} else 0


def command_structure_arbitrate(args: argparse.Namespace) -> int:
    source_paths = {
        "--crop-qc": args.crop_qc.resolve(),
        "--structure-segments": args.structure_segments.resolve(),
        "--ocsr-candidates": args.ocsr_candidates.resolve(),
        "--reaction-topology": args.reaction_topology.resolve(),
        "--multimodal-mapping": args.multimodal_mapping.resolve(),
    }
    if args.symbol_definitions is not None:
        source_paths["--symbol-definitions"] = args.symbol_definitions.resolve()
    if args.symbol_observations is not None:
        source_paths["--symbol-observations"] = args.symbol_observations.resolve()
    for flag, path in source_paths.items():
        if not path.is_file():
            raise SystemExit(f"{flag} does not exist: {path}")
    if args.rdkit_python is not None and args.rdkit_command_json is not None:
        raise SystemExit("Use either --rdkit-python or --rdkit-command-json, not both.")
    if args.rdkit_python is not None:
        runner = project_root() / "tools" / "local_rdkit_review_runner.py"
        command = (str(args.rdkit_python.resolve()), str(runner.resolve()))
    else:
        command = _parse_command_json(args.rdkit_command_json, "--rdkit-command-json") if args.rdkit_command_json else ()
    if not command:
        raise SystemExit("A fixed RDKit runtime is required: provide --rdkit-python or --rdkit-command-json.")
    config = load_config(args.config.resolve())
    run_id = args.run_id or datetime.now(UTC).strftime("structure-arbitrate-%Y%m%dT%H%M%SZ")
    context = RunContext(run_id=run_id, run_dir=(args.output_root / run_id).resolve(), config=config)
    module = StructureCandidateArbitrator(
        ArbitrationSettings(
            crop_qc_path=source_paths["--crop-qc"],
            structure_segments_path=source_paths["--structure-segments"],
            ocsr_candidates_path=source_paths["--ocsr-candidates"],
            reaction_topology_path=source_paths["--reaction-topology"],
            multimodal_mapping_path=source_paths["--multimodal-mapping"],
            symbol_definitions_path=source_paths.get("--symbol-definitions"),
            symbol_observations_path=source_paths.get("--symbol-observations"),
            segment_ids=_parse_identifiers(args.segments),
            render_review_images=not args.no_review_images,
        ),
        rdkit_comparator=JsonCommandRdkitComparator(command, timeout_seconds=args.rdkit_timeout),
        ai_reviewer=JsonDecisionFileReviewProvider(args.ai_review_decisions) if args.ai_review_decisions is not None else None,
        backrender_reviewer=JsonDecisionFileBackrenderProvider(args.backrender_review_decisions) if args.backrender_review_decisions is not None else None,
    )
    result = run_external_stage(context=context, module=module, explicit_inputs=source_paths)
    print(json.dumps({"run_id": run_id, "run_dir": str(context.run_dir), "status": result.status.value, "outputs": result.artifact["data"]["outputs"], "status_summary": result.artifact["data"]["status_summary"], "issues": result.artifact["issues"]}, ensure_ascii=False, indent=2))
    return 1 if result.status in {ModuleStatus.FAILED, ModuleStatus.BLOCKED_DEPENDENCY} else 0


def command_rdkit_validate(args: argparse.Namespace) -> int:
    source_paths = {
        "--resolved-structures": args.resolved_structures.resolve(),
        "--reaction-topology": args.reaction_topology.resolve(),
        "--multimodal-mapping": args.multimodal_mapping.resolve(),
        "--chemical-semantics": args.chemical_semantics.resolve(),
    }
    if args.symbol_definitions is not None:
        source_paths["--symbol-definitions"] = args.symbol_definitions.resolve()
    for flag, path in source_paths.items():
        if not path.is_file():
            raise SystemExit(f"{flag} does not exist: {path}")
    if args.rdkit_python is not None and args.rdkit_command_json is not None:
        raise SystemExit("Use either --rdkit-python or --rdkit-command-json, not both.")
    if args.rdkit_python is not None:
        runner = project_root() / "tools" / "local_rdkit_validation_runner.py"
        command = (str(args.rdkit_python.resolve()), str(runner.resolve()))
    else:
        command = _parse_command_json(args.rdkit_command_json, "--rdkit-command-json") if args.rdkit_command_json else ()
    if not command:
        raise SystemExit("A fixed RDKit runtime is required: provide --rdkit-python or --rdkit-command-json.")
    config = load_config(args.config.resolve())
    policy = config.get("rdkit_validation", {}) if isinstance(config.get("rdkit_validation"), dict) else {}
    mcs_timeout = args.mcs_timeout if args.mcs_timeout is not None else int(policy.get("mcs_timeout_seconds", 15))
    minimum_mapped = args.minimum_mapped_atom_fraction if args.minimum_mapped_atom_fraction is not None else float(policy.get("minimum_mapped_atom_fraction", 0.45))
    reaction_type_rules = policy.get("reaction_type_rules", {})
    reaction_type_rules = {str(key): str(value) for key, value in reaction_type_rules.items()} if isinstance(reaction_type_rules, dict) else {}
    if not 0 < minimum_mapped <= 1:
        raise SystemExit("--minimum-mapped-atom-fraction must be in (0, 1].")
    run_id = args.run_id or datetime.now(UTC).strftime("rdkit-validate-%Y%m%dT%H%M%SZ")
    context = RunContext(run_id=run_id, run_dir=(args.output_root / run_id).resolve(), config=config)
    module = RdkitChemicalValidator(
        RdkitValidationSettings(
            resolved_structures_path=source_paths["--resolved-structures"],
            reaction_topology_path=source_paths["--reaction-topology"],
            multimodal_mapping_path=source_paths["--multimodal-mapping"],
            chemical_semantics_path=source_paths["--chemical-semantics"],
            symbol_definitions_path=source_paths.get("--symbol-definitions"),
            mcs_timeout_seconds=mcs_timeout,
            minimum_mapped_atom_fraction=minimum_mapped,
            reaction_type_rules=reaction_type_rules,
            emit_inchi=False if args.no_inchi else bool(policy.get("emit_inchi", True)),
            resume=not args.no_resume,
            force=args.force,
            structure_ids=_parse_identifiers(args.structures),
            reaction_ids=_parse_identifiers(args.reactions),
        ),
        provider=JsonCommandRdkitValidationProvider(command, timeout_seconds=args.rdkit_timeout),
    )
    result = run_external_stage(context=context, module=module, explicit_inputs=source_paths, force=args.force)
    print(json.dumps({"run_id": run_id, "run_dir": str(context.run_dir), "status": result.status.value, "outputs": result.artifact["data"]["outputs"], "status_summary": result.artifact["data"]["status_summary"], "issues": result.artifact["issues"]}, ensure_ascii=False, indent=2))
    return 1 if result.status in {ModuleStatus.FAILED, ModuleStatus.BLOCKED_DEPENDENCY} else 0


def command_visual_structure_review(args: argparse.Namespace) -> int:
    source_paths = {
        "--validated-structures": args.validated_structures.resolve(),
        "--resolved-structures": args.resolved_structures.resolve(),
        "--structure-segments": args.structure_segments.resolve(),
        "--crop-qc": args.crop_qc.resolve(),
    }
    if args.symbol_definitions is not None:
        source_paths["--symbol-definitions"] = args.symbol_definitions.resolve()
    if args.file_review_receipt is not None:
        source_paths["--file-review-receipt"] = args.file_review_receipt.resolve()
    for flag, path in source_paths.items():
        if not path.is_file():
            raise SystemExit(f"{flag} does not exist: {path}")
    if args.rdkit_python is not None and args.rdkit_render_command_json is not None:
        raise SystemExit("Use either --rdkit-python or --rdkit-render-command-json, not both.")
    if args.rdkit_python is not None:
        runner = project_root() / "tools" / "local_rdkit_visual_render_runner.py"
        render_command = (str(args.rdkit_python.resolve()), str(runner.resolve()))
    else:
        render_command = _parse_command_json(args.rdkit_render_command_json, "--rdkit-render-command-json") if args.rdkit_render_command_json else ()
    if not render_command:
        raise SystemExit("A fixed RDKit runtime is required: provide --rdkit-python or --rdkit-render-command-json.")
    if args.file_review_receipt is not None and args.visual_review_command_json is not None:
        raise SystemExit("Use either --visual-review-command-json or --file-review-receipt, not both.")
    review_command = _parse_command_json(args.visual_review_command_json, "--visual-review-command-json") if args.visual_review_command_json else ()
    config = load_config(args.config.resolve())
    run_id = args.run_id or datetime.now(UTC).strftime("visual-structure-review-%Y%m%dT%H%M%SZ")
    context = RunContext(run_id=run_id, run_dir=(args.output_root / run_id).resolve(), config=config)
    reviewer = (
        ImportedFileVisualReviewer(args.file_review_receipt)
        if args.file_review_receipt is not None
        else JsonCommandVisualReviewer(review_command, timeout_seconds=args.review_timeout)
        if review_command
        else None
    )
    module = VisualStructureReviewer(
        VisualStructureReviewSettings(
            validated_structures_path=source_paths["--validated-structures"],
            resolved_structures_path=source_paths["--resolved-structures"],
            structure_segments_path=source_paths["--structure-segments"],
            crop_qc_path=source_paths["--crop-qc"],
            symbol_definitions_path=source_paths.get("--symbol-definitions"),
            structure_ids=_parse_identifiers(args.structures),
        ),
        renderer=JsonCommandRdkitStructureRenderer(render_command, timeout_seconds=args.rdkit_timeout),
        reviewer=reviewer,
    )
    result = run_external_stage(context=context, module=module, explicit_inputs=source_paths)
    print(json.dumps({"run_id": run_id, "run_dir": str(context.run_dir), "status": result.status.value, "outputs": result.artifact["data"]["outputs"], "status_summary": result.artifact["data"]["status_summary"], "issues": result.artifact["issues"]}, ensure_ascii=False, indent=2))
    return 1 if result.status in {ModuleStatus.FAILED, ModuleStatus.BLOCKED_DEPENDENCY} else 0


def command_visual_review_export(args: argparse.Namespace) -> int:
    try:
        result = FileVisualReviewExporter().export(
            bundle_path=args.review_bundle,
            package_root=args.package_root,
        )
    except FileReviewProtocolError as exc:
        print(json.dumps({"status": "FAILED", "error_code": exc.code, "error_message": str(exc)}, ensure_ascii=False, indent=2))
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def command_visual_review_import(args: argparse.Namespace) -> int:
    try:
        receipt = FileVisualReviewImporter().import_response(
            package_dir=args.package_dir,
            response_path=args.response,
            receipt_path=args.receipt,
            registry_path=args.registry,
        )
    except FileReviewProtocolError as exc:
        print(json.dumps({"status": "FAILED", "error_code": exc.code, "error_message": str(exc)}, ensure_ascii=False, indent=2))
        return 1
    print(
        json.dumps(
            {
                "status": receipt["status"],
                "request_id": receipt["request_id"],
                "structure_id": receipt["structure_id"],
                "receipt": str(args.receipt.resolve()),
                "response_sha256": receipt["response_sha256"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def command_reaction_graph(args: argparse.Namespace) -> int:
    source_paths = {
        "--validated-structures": args.validated_structures.resolve(),
        "--validated-reactions": args.validated_reactions.resolve(),
        "--visual-reviews": args.visual_reviews.resolve(),
        "--resolved-structures": args.resolved_structures.resolve(),
        "--reaction-topology": args.reaction_topology.resolve(),
        "--multimodal-mapping": args.multimodal_mapping.resolve(),
        "--chemical-semantics": args.chemical_semantics.resolve(),
    }
    if args.symbol_definitions is not None:
        source_paths["--symbol-definitions"] = args.symbol_definitions.resolve()
    for flag, path in source_paths.items():
        if not path.is_file():
            raise SystemExit(f"{flag} does not exist: {path}")
    config = load_config(args.config.resolve())
    run_id = args.run_id or datetime.now(UTC).strftime("reaction-graph-%Y%m%dT%H%M%SZ")
    context = RunContext(run_id=run_id, run_dir=(args.output_root / run_id).resolve(), config=config)
    module = ReactionGraphBuilder(
        ReactionGraphSettings(
            validated_structures_path=source_paths["--validated-structures"],
            validated_reactions_path=source_paths["--validated-reactions"],
            visual_reviews_path=source_paths["--visual-reviews"],
            resolved_structures_path=source_paths["--resolved-structures"],
            reaction_topology_path=source_paths["--reaction-topology"],
            multimodal_mapping_path=source_paths["--multimodal-mapping"],
            chemical_semantics_path=source_paths["--chemical-semantics"],
            symbol_definitions_path=source_paths.get("--symbol-definitions"),
            reaction_ids=_parse_identifiers(args.reactions),
            resume=not args.no_resume,
            force=args.force,
        )
    )
    result = run_external_stage(context=context, module=module, explicit_inputs=source_paths, force=args.force)
    print(json.dumps({"run_id": run_id, "run_dir": str(context.run_dir), "status": result.status.value, "outputs": result.artifact["data"]["outputs"], "graph_status": result.artifact["data"]["graph_status"], "status_summary": result.artifact["data"]["status_summary"], "issues": result.artifact["issues"]}, ensure_ascii=False, indent=2))
    return 1 if result.status in {ModuleStatus.FAILED, ModuleStatus.BLOCKED_DEPENDENCY} else 0


def command_aho_export(args: argparse.Namespace) -> int:
    paths = {
        "--reaction-graph": args.reaction_graph.resolve(),
        "--graph-build-report": args.graph_build_report.resolve(),
        "--graph-review-queue": args.graph_review_queue.resolve(),
        "--reference-csv": args.reference_csv.resolve(),
    }
    for flag, path in paths.items():
        if not path.is_file():
            raise SystemExit(f"{flag} does not exist: {path}")
    config = load_config(args.config.resolve())
    run_id = args.run_id or datetime.now(UTC).strftime("aho-export-%Y%m%dT%H%M%SZ")
    context = RunContext(run_id=run_id, run_dir=(args.output_root / run_id).resolve(), config=config)
    module = AhoCsvExporter(
        AhoExportSettings(
            reaction_graph_path=paths["--reaction-graph"],
            graph_build_report_path=paths["--graph-build-report"],
            graph_review_queue_path=paths["--graph-review-queue"],
            reference_csv_path=paths["--reference-csv"],
            export_optimization=args.export_optimization,
            export_control_experiment=args.export_control_experiment,
            allow_reagent_as_additive=args.allow_reagent_as_additive,
            resume=not args.no_resume,
            force=args.force,
        )
    )
    result = run_external_stage(context=context, module=module, explicit_inputs=paths, force=args.force)
    print(json.dumps({"run_id": run_id, "run_dir": str(context.run_dir), "status": result.status.value, "outputs": result.artifact["data"]["outputs"], "report": result.artifact["data"]["report"], "issues": result.artifact["issues"]}, ensure_ascii=False, indent=2))
    return 1 if result.status in {ModuleStatus.FAILED, ModuleStatus.BLOCKED_DEPENDENCY} else 0


def _parse_artifact_bindings(values: list[str]) -> dict[str, Path]:
    bindings: dict[str, Path] = {}
    for value in values:
        if "=" not in value:
            raise SystemExit(f"--artifact must use NAME=PATH, received: {value}")
        name, path = value.split("=", 1)
        if not name or not path:
            raise SystemExit(f"--artifact must use NAME=PATH, received: {value}")
        if name in bindings:
            raise SystemExit(f"Duplicate --artifact binding: {name}")
        bindings[name] = Path(path)
    return bindings


def command_preflight(args: argparse.Namespace) -> int:
    run_id = args.run_id or datetime.now(UTC).strftime("preflight-%Y%m%dT%H%M%SZ")
    destination = (args.output_root / run_id / "artifacts" / "release_gate").resolve()
    report, _ = ReleasePreflight(args.config, args.input, args.output_root).write(destination)
    print(json.dumps({"run_id": run_id, "status": report["status"], "preflight_pass": report["preflight_pass"], "outputs": {"preflight_report": str(destination / "preflight_report.json"), "environment_manifest": str(destination / "environment_manifest.json")}, "blocking_issues": report["blocking_issues"]}, ensure_ascii=False, indent=2))
    return 0 if report["preflight_pass"] else 1


def command_test_readiness(args: argparse.Namespace) -> int:
    run_id = args.run_id or datetime.now(UTC).strftime("test-readiness-%Y%m%dT%H%M%SZ")
    destination = (args.output_root / run_id / "artifacts" / "release_gate").resolve()
    result = ReleaseReadinessRunner(args.config, args.input, args.output_root, _parse_artifact_bindings(args.artifact)).write(destination)
    report = result["report"]
    print(
        json.dumps(
            {
                "run_id": run_id,
                "preflight_pass": report["preflight_pass"],
                "minimum_golden_fixtures_ready": report["minimum_golden_fixtures_ready"],
                "ready_for_single_reaction_smoke_test": report["ready_for_single_reaction_smoke_test"],
                "ready_for_full_paper_test": report["ready_for_full_paper_test"],
                "ready_for_real_test": report["ready_for_real_test"],
                "outputs": {
                    "test_readiness_report": str(destination / "test_readiness_report.json"),
                    "environment_manifest": str(destination / "environment_manifest.json"),
                    "cache_invalidation_report": str(destination / "cache_invalidation_report.json"),
                },
                "blocking_issues": report["blocking_issues"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0 if report["ready_for_real_test"] else 1


def command_schema_audit(args: argparse.Namespace) -> int:
    report = FrozenSchemaAuditor(args.freeze).write(_parse_artifact_bindings(args.artifact), args.output.resolve())
    print(json.dumps({"passed": report["passed"], "schema_version": report["schema_version"], "output": str(args.output.resolve()), "records": report["records"]}, ensure_ascii=False, indent=2))
    return 0 if report["passed"] else 1


def _entity_registry_from_config(path: Path) -> EntityRegistry:
    config = load_config(path.resolve()).get("entity_registry")
    if not isinstance(config, dict):
        raise SystemExit("entity_registry YAML section is required")
    root = project_root()
    try:
        entities = [(root / str(config[key])).resolve() for key in ("ligand_registry", "catalyst_registry")]
        bindings = (root / str(config["doi_bindings"])).resolve()
    except KeyError as exc:
        raise SystemExit(f"Missing entity registry path key: {exc}") from exc
    return EntityRegistry(entities, bindings)


def command_entity_registry_validate(args: argparse.Namespace) -> int:
    registry = _entity_registry_from_config(args.config)
    run_id = args.run_id or datetime.now(UTC).strftime("entity-registry-%Y%m%dT%H%M%SZ")
    output = (args.output_root / run_id / "artifacts" / "entity_registry" / "entity_registry_validation.json").resolve()
    report = registry.write_validation_report(output)
    print(json.dumps({"run_id": run_id, "valid": report["valid"], "output": str(output), "entity_count": report["entity_count"], "binding_count": report["binding_count"], "errors": report["errors"], "warnings": report["warnings"]}, ensure_ascii=False, indent=2))
    return 0 if report["valid"] else 1


def command_entity_registry_lookup(args: argparse.Namespace) -> int:
    result = _entity_registry_from_config(args.config).resolve(args.name, args.doi, entity_type=args.entity_type)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] == "DOI_ENTITY_VERIFIED" else 1


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "mock-run":
        return command_mock_run(args)
    if args.command == "show-stages":
        return command_show_stages()
    if args.command == "cache-plan":
        return command_cache_plan(args)
    if args.command == "run-stage":
        return command_run_stage(args)
    if args.command == "validate-artifact":
        return command_validate_artifact(args.path)
    if args.command == "schema-audit":
        return command_schema_audit(args)
    if args.command == "document-layout":
        return command_document_layout(args)
    if args.command == "chemical-semantics":
        return command_chemical_semantics(args)
    if args.command == "reaction-topology":
        return command_reaction_topology(args)
    if args.command == "multimodal-mapping":
        return command_multimodal_mapping(args)
    if args.command == "structure-segments":
        return command_structure_segments(args)
    if args.command == "crop-qc":
        return command_crop_qc(args)
    if args.command == "ocsr-candidates":
        return command_ocsr_candidates(args)
    if args.command == "symbol-observations":
        return command_symbol_observations(args)
    if args.command == "symbol-definitions":
        return command_symbol_definitions(args)
    if args.command == "structure-arbitrate":
        return command_structure_arbitrate(args)
    if args.command == "rdkit-validate":
        return command_rdkit_validate(args)
    if args.command == "visual-structure-review":
        return command_visual_structure_review(args)
    if args.command == "visual-review-export":
        return command_visual_review_export(args)
    if args.command == "visual-review-import":
        return command_visual_review_import(args)
    if args.command == "reaction-graph":
        return command_reaction_graph(args)
    if args.command == "aho-export":
        return command_aho_export(args)
    if args.command == "preflight":
        return command_preflight(args)
    if args.command == "test-readiness":
        return command_test_readiness(args)
    if args.command == "entity-registry-validate":
        return command_entity_registry_validate(args)
    if args.command == "entity-registry-lookup":
        return command_entity_registry_lookup(args)
    raise AssertionError(args.command)
