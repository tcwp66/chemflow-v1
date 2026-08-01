from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Sequence

from chem_workflow.config import load_config
from chem_workflow.io import atomic_write_json, load_json, sha256_file
from chem_workflow.orchestration.cache_coordinator import CacheCoordinator
from chem_workflow.orchestration.checkpoint import run_external_stage
from chem_workflow.modules.document_parser import MinerUDocumentParser, MinerUSettings
from chem_workflow.modules.crop_qc import CropQcSettings, CropQualityGate
from chem_workflow.modules.multimodal_mapper import MultimodalMappingSettings, ReactionMultimodalMapper
from chem_workflow.modules.ocsr import DecimerImageTransformerAdapter, DecimerTransformerBackend, DualOcsrCandidateGenerator, OcsrSettings, PersistentMolScribeWorkerAdapter
from chem_workflow.modules.ocsr.input_quality import OcsrInputPolicy
from chem_workflow.modules.structure_resolver import ArbitrationSettings, JsonCommandRdkitComparator, StructureCandidateArbitrator
from chem_workflow.modules.structure_resolver.review import ImportedAiVisionProposalReviewer, JsonDecisionFileBackrenderProvider, JsonDecisionFileReviewProvider
from chem_workflow.modules.structure_resolver.ai_proposal_exchange import AiProposalExchangeError, AiVisionProposalExporter, AiVisionProposalImporter
from chem_workflow.modules.semantic_parser import OpenChemIESemanticParser, SymbolDefinitionResolver, SymbolDefinitionSettings, TextSemanticSettings
from chem_workflow.modules.paper_evidence_index import PaperEvidenceIndexer, PaperEvidenceIndexerSettings
from chem_workflow.modules.candidate_evidence import CandidateEvidenceRetriever, CandidateEvidenceRetrieverSettings
from chem_workflow.modules.evidence_arbitration import EvidenceArbitrator, EvidenceArbitratorSettings
from chem_workflow.modules.symbol_observer import SymbolObservationSettings, SymbolVisualObserver
from chem_workflow.modules.figure_label_resolver import FigureLabelResolver, FigureLabelSettings
from chem_workflow.modules.figure_label_resolver.scope_redetection_runner import ScopeRedetectionRunner, ScopeRedetectionSettings
from chem_workflow.modules.figure_label_resolver.structure_crop_refiner import StructureCropRefiner, StructureCropRefinerSettings
from chem_workflow.modules.figure_label_resolver.structure_detector_adapter import JsonlPersistentLocalStructureDetector, RemoteStructureDetector
from chem_workflow.modules.scope_semantic_resolver import ScopeSemanticResolver, ScopeSemanticSettings
from chem_workflow.modules.topology_resume import TopologyResumeResolver, TopologyResumeSettings
from chem_workflow.modules.formal_resume import ArtifactEnvelopeAdapter, ReviewChannel, ReviewResumeStatus, TopologyPromotionValidator
from chem_workflow.modules.partial_results import PartialResultsResumeResolver, PartialResultsResumeSettings
from chem_workflow.modules.scope_series_expander import ScopeSeriesExpander, ScopeSeriesExpanderSettings
from chem_workflow.modules.scope_reaction_instances import ScopeReactionInstanceBuilder, ScopeReactionInstanceSettings
from chem_workflow.modules.scope_csv_exporter import ScopeCsvExporter, ScopeCsvExportSettings
from chem_workflow.modules.scope_semantic_attestation_v2 import ScopeSemanticAttestationV2, ScopeSemanticAttestationV2Settings
from chem_workflow.modules.scope_card_result_binding_v2 import ScopeCardResultBindingResolverV2, ScopeCardResultBindingV2Settings
from chem_workflow.modules.scope_semantic_resolver_v2 import ScopeSemanticResolverV2, ScopeSemanticV2Settings
from chem_workflow.modules.multimodal_binding_resolver_v2 import MultimodalBindingResolverV2, MultimodalBindingResolverV2Settings
from chem_workflow.modules.scope_pair_tasks_v2 import ScopeSeriesExpanderV2, ScopeSeriesExpanderV2Settings
from chem_workflow.modules.reaction_instances_v2 import ScopeReactionInstanceBuilderV2, ScopeReactionInstanceV2Settings
from chem_workflow.modules.scope_csv_exporter_v2 import ScopeCsvExporterV2, ScopeCsvExportV2Settings
from chem_workflow.modules.codex_direct_delivery import (
    CodexDirectDeliveryExporter,
    CodexDirectDeliverySettings,
    DirectOcsrError,
    collect_raw_molscribe_candidates,
)
from chem_workflow.modules.series_reaction_resolver import SeriesReactionResolver, SeriesReactionSettings
from chem_workflow.modules.structure_segmenter import DecimerStructureSegmenter, SegmentationSettings
from chem_workflow.modules.reaction_scene import ReactionSceneBuilder, ReactionSceneSettings
from chem_workflow.modules.ai_scene_planner import AiScenePlanSettings, AiScenePlanner, JsonCommandScenePlanner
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
from chem_workflow.modules.stereo_evidence import JsonCommandStereoAuditor, StereoEvidenceResolver, StereoEvidenceSettings
from chem_workflow.modules.structure_identity import StructureIdentityResolver, StructureIdentitySettings
from chem_workflow.modules.structure_state_machine import (
    StructureStateMachine,
    StructureStateMachineSettings,
    bundle_reviewer_receipts,
    preflight_reviewer_requests,
)
from chem_workflow.modules.source_evidence_recovery import (
    SourceEvidenceRecoveryPlanner,
    SourceEvidenceRecoveryPlannerSettings,
    bundle_source_evidence_recovery_receipts,
)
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
from chem_workflow.modules.quality_control.provider import JsonCommandQualityProvider
from chem_workflow.modules.condition_structuring import (
    ConditionObservationImporter,
    ConditionObservationImportSettings,
    ConditionStructuringCompiler,
    ConditionStructuringSettings,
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
from chem_workflow.orchestration.smoke_harness import SMOKE_STAGE_PLANS, build_smoke_matrix, production_structure_dependency_conflict, rebuild_fixture_manifest
from chem_workflow.orchestration.structure_crop_smoke import run_structure_crop_real_smoke
from chem_workflow.orchestration.instance_structure_smoke import finalize_instance_structure_real_smoke, run_instance_structure_real_smoke
from chem_workflow.schemas import SCHEMA_REGISTRY
from chem_workflow.schemas.common import make_artifact, validate_artifact
from chem_workflow.schemas.topology_resume import FIXTURE_MANIFEST_VALIDATION_SCHEMA, FIXTURE_MANIFEST_VALIDATION_SCHEMA_NAME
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
    semantics.add_argument("--openchemie-worker-command-json", default=None, help="JSON array for a persistent UTF-8 OpenChemIE text worker; mutually exclusive with --openchemie-command")
    semantics.add_argument("--openchemie-startup-timeout", type=int, default=360, help="Bounded cold-start timeout for the persistent OpenChemIE text worker")
    semantics.add_argument("--openchemie-inference-timeout", type=int, default=60, help="Bounded warm inference timeout per retrieved text window")
    semantics.add_argument(
        "--openchemie-command",
        nargs=argparse.REMAINDER,
        default=(),
        help="Optional complete OpenChemIE runner command. It must be the final CLI option and receives JSON via stdin.",
    )

    evidence_index = subparsers.add_parser(
        "paper-evidence-index",
        help="Build one deterministic paper-local evidence index from public layout and semantic artifacts",
    )
    evidence_index.add_argument("--document-layout", type=Path, required=True)
    evidence_index.add_argument("--chemical-semantics", type=Path, required=True)
    evidence_index.add_argument("--si-layout", type=Path, action="append", default=[], help="Optional public SI layout artifact; repeat for multiple SI files")
    evidence_index.add_argument("--output-root", type=Path, default=project_root() / "runs")
    evidence_index.add_argument("--run-id", default=None)
    evidence_index.add_argument("--config", type=Path, default=project_root() / "config" / "default.yaml")

    candidate_evidence = subparsers.add_parser(
        "candidate-evidence-bundles",
        help="Create per-compound local evidence bundles and an immutable OCSR candidate store",
    )
    candidate_evidence.add_argument("--paper-evidence-index", type=Path, required=True)
    candidate_evidence.add_argument("--crop-qc", type=Path, required=True)
    candidate_evidence.add_argument("--ocsr-candidates", type=Path, required=True)
    candidate_evidence.add_argument("--validated-structures", type=Path, default=None)
    candidate_evidence.add_argument("--visual-structure-review", type=Path, default=None)
    candidate_evidence.add_argument("--stereo-evidence", type=Path, default=None)
    candidate_evidence.add_argument("--output-root", type=Path, default=project_root() / "runs")
    candidate_evidence.add_argument("--run-id", default=None)
    candidate_evidence.add_argument("--config", type=Path, default=project_root() / "config" / "default.yaml")

    evidence_arbitrate = subparsers.add_parser(
        "evidence-arbitrate",
        help="Rank archived candidates and write validated/supported/unresolved/contradicted sidecars without formal release",
    )
    evidence_arbitrate.add_argument("--candidate-evidence", type=Path, required=True)
    evidence_arbitrate.add_argument("--output-root", type=Path, default=project_root() / "runs")
    evidence_arbitrate.add_argument("--run-id", default=None)
    evidence_arbitrate.add_argument("--config", type=Path, default=project_root() / "config" / "default.yaml")

    topology = subparsers.add_parser(
        "reaction-topology",
        help="Use the global text semantic contract to target public page regions, then run candidate-only OpenChemIE visual topology",
    )
    topology.add_argument("--document-layout", type=Path, required=True, help="Public document_layout.json only")
    topology.add_argument("--chemical-semantics", type=Path, required=True, help="Public chemical_semantics.json; supplies non-releasing reaction target labels")
    topology.add_argument("--output-root", type=Path, default=project_root() / "runs")
    topology.add_argument("--run-id", default=None)
    topology.add_argument("--config", type=Path, default=project_root() / "config" / "default.yaml")
    topology.add_argument("--openchemie-endpoint", default=None, help="Optional MolDetect-only local HTTP endpoint, for example http://127.0.0.1:18101")
    topology.add_argument("--openchemie-endpoint-manifest", type=Path, default=None, help="Immutable service manifest for the configured HTTP endpoint")
    topology.add_argument("--openchemie-endpoint-manifest-sha256", default=None, help="Pinned 64-hex service-manifest identity when the manifest file is managed outside this run host")
    topology.add_argument("--openchemie-endpoint-checkpoint-sha256", default=None, help="Pinned 64-hex checkpoint identity for the configured HTTP endpoint")
    topology.add_argument("--openchemie-runtime-manifest", type=Path, default=None, help="Immutable runtime manifest required for every configured OpenChemIE image backend")
    topology.add_argument("--openchemie-worker-command-json", default=None, help="JSON array for one persistent UTF-8 OpenChemIE image-topology JSONL worker; the bundled runner command must include --serve")
    topology.add_argument("--openchemie-worker-model-path", action="append", type=Path, default=[], help="Pinned OpenChemIE/RxnScribe model file or directory; repeat for every model asset loaded by the persistent worker")
    topology.add_argument("--openchemie-worker-startup-timeout", type=int, default=360, help="Bounded cold-start timeout for the persistent image-topology worker")
    topology.add_argument("--openchemie-worker-inference-timeout", type=int, default=180, help="Bounded per-Figure inference timeout for the persistent image-topology worker")
    topology.add_argument("--prefer-rendered-page-crops", action="store_true", help="Use deterministic crops from the public rendered-page evidence instead of MinerU figure assets; intended for a validated high-DPI re-run")
    topology.add_argument("--allow-one-shot-openchemie-compatibility", action="store_true", help="Explicitly allow the legacy per-Figure command path for compatibility diagnostics; production model runs must use the persistent worker")
    topology.add_argument(
        "--openchemie-command",
        nargs=argparse.REMAINDER,
        default=(),
        help="Legacy compatibility-only topology runner. Requires --allow-one-shot-openchemie-compatibility; it must be the final CLI option and receives Figure JSON via stdin.",
    )
    topology.add_argument("--no-visualization", action="store_true")

    mapping = subparsers.add_parser(
        "multimodal-mapping",
        help="Bind semantic reaction roles to explicit visual labels; topology is optional diagnostic support for template-free scenes",
    )
    mapping.add_argument("--chemical-semantics", type=Path, required=True)
    mapping.add_argument("--reaction-topology", type=Path, required=True)
    mapping.add_argument("--figure-labels", type=Path, default=None, help="Optional FigureLabelResolver artifact; only explicit observed labels are consumed")
    mapping.add_argument("--output-root", type=Path, default=project_root() / "runs")
    mapping.add_argument("--run-id", default=None)
    mapping.add_argument("--config", type=Path, default=project_root() / "config" / "default.yaml")

    reaction_scene = subparsers.add_parser(
        "reaction-scene",
        help="Build the semantic-first visual scene dispatch before segmentation or OCSR",
    )
    reaction_scene.add_argument("--chemical-semantics", type=Path, required=True)
    reaction_scene.add_argument("--reaction-topology", type=Path, required=True)
    reaction_scene.add_argument("--multimodal-mapping", type=Path, required=True)
    reaction_scene.add_argument("--paper-evidence-index", type=Path, default=None, help="Optional public paper_evidence_index artifact used only to recover a non-releasing TEXT_PARTIAL reaction universe when semantic events are empty")
    reaction_scene.add_argument("--output-root", type=Path, default=project_root() / "runs")
    reaction_scene.add_argument("--run-id", default=None)
    reaction_scene.add_argument("--config", type=Path, default=project_root() / "config" / "default.yaml")

    ai_scene_plan = subparsers.add_parser(
        "ai-scene-plan",
        help="Use a bounded visual AI to separate shared templates from repeated Scope/example cards before crop generation",
    )
    ai_scene_plan.add_argument("--reaction-scene", type=Path, required=True)
    ai_scene_plan.add_argument("--reaction-topology", type=Path, required=True)
    ai_scene_plan.add_argument("--planner-command-json", default=None, help="JSON array for a geometry-only multimodal scene-planner command")
    ai_scene_plan.add_argument("--openai-scene-planner", action="store_true", help="Use tools/local_openai_scene_planner.py with a locally configured OpenAI API key")
    ai_scene_plan.add_argument("--planner-timeout", type=int, default=180)
    ai_scene_plan.add_argument("--min-instance-confidence", type=float, default=0.50)
    ai_scene_plan.add_argument("--figures", default=None, help="Optional comma-separated Figure IDs for a bounded run")
    ai_scene_plan.add_argument("--output-root", type=Path, default=project_root() / "runs")
    ai_scene_plan.add_argument("--run-id", default=None)
    ai_scene_plan.add_argument("--config", type=Path, default=project_root() / "config" / "default.yaml")

    figure_labels = subparsers.add_parser(
        "figure-labels",
        help="Resolve native/Figure text, result-line Scope cards, and global bindings; never changes topology",
    )
    figure_labels.add_argument("--document-layout", type=Path, required=True)
    figure_labels.add_argument("--reaction-topology", type=Path, required=True)
    figure_labels.add_argument("--structure-segments", type=Path, default=None, help="Optional public segmentation artifact used only as structure geometry")
    figure_labels.add_argument("--ocr-command-json", default=None, help="JSON array for one persistent Figure-text OCR worker command")
    figure_labels.add_argument("--ocr-timeout", type=int, default=60)
    figure_labels.add_argument("--ocr-scale", type=int, default=1)
    figure_labels.add_argument("--structure-detector-command-json", default=None, help="JSON array for one persistent local structure-detector JSONL worker used only for card-region re-detection")
    figure_labels.add_argument("--structure-redetect-endpoint", default=None, help="Optional existing local MolDetect /locate endpoint for result-line-anchored, crop-QC-pending structure recapture")
    figure_labels.add_argument("--figures", default=None, help="Optional comma-separated Figure IDs for bounded resolution")
    figure_labels.add_argument("--segments", default=None, help="Optional comma-separated DECIMER segment IDs for a bounded label run")
    figure_labels.add_argument("--no-visualization", action="store_true")
    figure_labels.add_argument("--output-root", type=Path, default=project_root() / "runs")
    figure_labels.add_argument("--run-id", default=None)
    figure_labels.add_argument("--config", type=Path, default=project_root() / "config" / "default.yaml")

    scope_redetect = subparsers.add_parser(
        "scope-redetect",
        help="Run existing Scope-card redetection tasks inside their recorded card_region only; never reruns OCR/Census or releases Scope/Graph/CSV",
    )
    scope_redetect.add_argument("--figure-labels", type=Path, required=True)
    scope_redetect.add_argument("--structure-redetection-tasks", type=Path, required=True)
    scope_redetect.add_argument("--scope-cards", type=Path, required=True)
    scope_redetect.add_argument("--scope-card-regions", type=Path, required=True)
    scope_redetect.add_argument("--structure-detector-command-json", default=None, help="JSON array for the required persistent local UTF-8 JSONL real detector")
    scope_redetect.add_argument("--structure-redetect-endpoint", default=None, help="Existing real MolDetect /locate endpoint; mutually exclusive with local worker")
    scope_redetect.add_argument("--detector-timeout", type=int, default=180)
    scope_redetect.add_argument("--output-root", type=Path, default=project_root() / "runs")
    scope_redetect.add_argument("--run-id", default=None)
    scope_redetect.add_argument("--config", type=Path, default=project_root() / "config" / "default.yaml")

    scope_crop_refine = subparsers.add_parser(
        "scope-crop-refine",
        help="Refine real detector boxes into original-Figure component crops; never creates production segments or releases Scope/Graph/CSV",
    )
    scope_crop_refine.add_argument("--structure-redetection-results", type=Path, required=True)
    scope_crop_refine.add_argument("--figure-labels", type=Path, required=True)
    scope_crop_refine.add_argument("--scope-cards", type=Path, required=True)
    scope_crop_refine.add_argument("--model-input-mode", choices=("RAW_RECTANGULAR_CROP", "MASKED_EXPERIMENTAL"), default="RAW_RECTANGULAR_CROP", help="RAW_RECTANGULAR_CROP is the only enabled mode. MASKED_EXPERIMENTAL is reserved and rejected until separately validated.")
    scope_crop_refine.add_argument("--masked-input-enabled", action="store_true", help="Reserved experimental switch; rejected by this production-safe component.")
    scope_crop_refine.add_argument("--adaptive-max-iterations", type=int, default=6, help="Bounded Shape-guided AdaptiveCropController iterations; every iteration re-crops the original Figure.")
    scope_crop_refine.add_argument("--parent-page-raster", type=Path, default=None, help="Optional declared parent page raster. Each task must still contain a reversible Figure-to-page transform; no placement is inferred.")
    scope_crop_refine.add_argument("--high-resolution-pdf", type=Path, default=None, help="Optional original PDF used only for page-level real-pixel recovery when tasks declare Figure-to-page coordinates.")
    scope_crop_refine.add_argument("--pdf-page-number", type=int, default=None, help="One-based page number for --high-resolution-pdf; required for a PDF page render.")
    scope_crop_refine.add_argument("--high-resolution-render-dpi", type=int, default=600, help="DPI for an optional original-PDF page recovery raster.")
    scope_crop_refine.add_argument("--diagnostic-ocsr", action="store_true", help="Run a strictly non-releasing MolScribe/RDKit/render diagnostic only for a safe-margin-shortfall crop.")
    scope_crop_refine.add_argument("--diagnostic-molscribe-worker-command-json", default=None, help="Persistent real MolScribe UTF-8 JSONL worker command for optional diagnostics.")
    scope_crop_refine.add_argument("--diagnostic-molscribe-checkpoint", type=Path, default=None, help="Immutable MolScribe checkpoint for optional diagnostics.")
    scope_crop_refine.add_argument("--diagnostic-rdkit-command-json", default=None, help="Pinned RDKit validator command for optional diagnostics.")
    scope_crop_refine.add_argument("--diagnostic-rdkit-render-command-json", default=None, help="Pinned RDKit renderer command for optional diagnostics.")
    scope_crop_refine.add_argument("--diagnostic-stereo-audit-command-json", default=None, help="Pinned StereoEvidence audit command for optional diagnostics.")
    scope_crop_refine.add_argument("--diagnostic-visual-review-response", type=Path, default=None, help="Optional hash-bound blind visual-review observations for diagnostic RDKit renders; never changes crop QC or release.")
    scope_crop_refine.add_argument("--output-root", type=Path, default=project_root() / "runs")
    scope_crop_refine.add_argument("--run-id", default=None)
    scope_crop_refine.add_argument("--config", type=Path, default=project_root() / "config" / "default.yaml")

    scope_semantics = subparsers.add_parser(
        "scope-semantics",
        help="Classify template and displayed-instance roles in a substrate-scope figure; never creates a molecular graph",
    )
    scope_semantics.add_argument("--document-layout", type=Path, required=True)
    scope_semantics.add_argument("--chemical-semantics", type=Path, required=True)
    scope_semantics.add_argument("--reaction-topology", type=Path, required=True)
    scope_semantics.add_argument("--figure-labels", type=Path, required=True)
    scope_semantics.add_argument("--structure-label-mapping", type=Path, default=None, help="Optional formal structure_label_mapping.json; defaults to the sidecar recorded by figure-labels")
    scope_semantics.add_argument("--figures", default=None, help="Optional comma-separated Figure IDs for bounded resolution")
    scope_semantics.add_argument("--output-root", type=Path, default=project_root() / "runs")
    scope_semantics.add_argument("--run-id", default=None)
    scope_semantics.add_argument("--config", type=Path, default=project_root() / "config" / "default.yaml")

    topology_resume = subparsers.add_parser(
        "topology-resume",
        help="Resume only topology evidence fusion from verified existing artifacts; never reruns PDF parsing, OCR, or models",
    )
    topology_resume.add_argument("--document-layout", type=Path, required=True)
    topology_resume.add_argument("--chemical-semantics", type=Path, required=True)
    topology_resume.add_argument("--reaction-topology", type=Path, required=True)
    topology_resume.add_argument("--figure-labels", type=Path, required=True)
    topology_resume.add_argument("--figure-label-resolution-report", type=Path, required=True)
    topology_resume.add_argument("--scope-cards", type=Path, required=True)
    topology_resume.add_argument("--structure-label-mapping", type=Path, required=True)
    topology_resume.add_argument("--scope-semantics", type=Path, required=True)
    topology_resume.add_argument("--review-decisions", type=Path, default=None, help="Optional bounded review-decision envelope tied to the generated review-queue SHA256")
    topology_resume.add_argument("--output-root", type=Path, default=project_root() / "runs")
    topology_resume.add_argument("--run-id", default=None)
    topology_resume.add_argument("--config", type=Path, default=project_root() / "config" / "default.yaml")

    formal_resume = subparsers.add_parser(
        "formal-recovery-resume",
        help="Envelope verified public checkpoints and revalidate topology without re-running any model",
    )
    formal_resume.add_argument("--chemical-semantics", type=Path, required=True)
    formal_resume.add_argument("--figure-labels", type=Path, required=True)
    formal_resume.add_argument("--topology-resume", type=Path, required=True)
    formal_resume.add_argument("--topology-fusion-report", type=Path, required=True)
    formal_resume.add_argument("--multimodal-mapping", type=Path, default=None)
    formal_resume.add_argument("--scope-cards", type=Path, default=None)
    formal_resume.add_argument("--structure-label-mapping", type=Path, default=None)
    formal_resume.add_argument("--confirmed-structure-pool", type=Path, default=None)
    formal_resume.add_argument("--output-dir", type=Path, required=True)
    formal_resume.add_argument("--run-id", required=True)

    review_resume_status = subparsers.add_parser(
        "review-resume-status",
        help="Report whether imported external-review receipts are complete; never runs downstream stages or changes release flags",
    )
    review_resume_status.add_argument("--visual-package-root", type=Path, default=None)
    review_resume_status.add_argument("--visual-import-registry", type=Path, default=None)
    review_resume_status.add_argument("--ai-package-root", type=Path, default=None)
    review_resume_status.add_argument("--ai-import-registry", type=Path, default=None)
    review_resume_status.add_argument("--output", type=Path, required=True)

    partial_results_resume = subparsers.add_parser(
        "partial-results-resume",
        help="Read existing fingerprinted checkpoints and emit non-formal field-level partial results; never invokes models or releases Graph/CSV",
    )
    partial_results_resume.add_argument("--scope-cards", type=Path, required=True)
    partial_results_resume.add_argument("--structure-label-mapping", type=Path, required=True)
    partial_results_resume.add_argument("--result-line-tokens", type=Path, required=True)
    partial_results_resume.add_argument("--topology-resume-report", type=Path, required=True)
    partial_results_resume.add_argument("--topology-unresolved-objects", type=Path, required=True)
    partial_results_resume.add_argument("--confirmed-structure-pool", type=Path, default=None, help="Optional existing structure_identity confirmed_structure_pool checkpoint; no historical pool is accepted without schema and fingerprint proof")
    partial_results_resume.add_argument("--scope-card-result-bindings-v2", type=Path, default=None, help="Optional public v2 unique ScopeCard/result-line bindings; enables non-formal enumerated-product records without inferring a reaction pair")
    partial_results_resume.add_argument("--output-root", type=Path, default=project_root() / "runs")
    partial_results_resume.add_argument("--run-id", default=None)
    partial_results_resume.add_argument("--config", type=Path, default=project_root() / "config" / "default.yaml")

    scope_expand = subparsers.add_parser("scope-expand", help="Expand confirmed Scope product instances into non-releasing suffix-matched pair tasks")
    scope_expand.add_argument("--scope-semantics", type=Path, required=True); scope_expand.add_argument("--output-root", type=Path, default=project_root()/"runs"); scope_expand.add_argument("--run-id", default=None); scope_expand.add_argument("--config", type=Path, default=project_root()/"config"/"default.yaml")
    build_instances = subparsers.add_parser("build-reaction-instances", help="Build per-instance reactions only after product and template RDKit gates pass")
    build_instances.add_argument("--pair-tasks",type=Path,required=True);build_instances.add_argument("--validated-structures",type=Path,default=None,help="Optional validated_structures envelope/projection; omission creates explicit blocked audit rows only");build_instances.add_argument("--series-reactions",type=Path,default=None,help="Optional template-delta artifact; omission creates explicit blocked audit rows only");build_instances.add_argument("--rdkit-command-json",default=None);build_instances.add_argument("--rdkit-timeout",type=int,default=60);build_instances.add_argument("--output-root",type=Path,default=project_root()/"runs");build_instances.add_argument("--run-id",default=None);build_instances.add_argument("--config",type=Path,default=project_root()/"config"/"default.yaml")
    scope_csv = subparsers.add_parser("export-scope-csv", help="Write released Scope instances to delivery CSV and all instances to audit CSV")
    scope_csv.add_argument("--reaction-instances",type=Path,required=True);scope_csv.add_argument("--output-root",type=Path,default=project_root()/"runs");scope_csv.add_argument("--run-id",default=None);scope_csv.add_argument("--config",type=Path,default=project_root()/"config"/"default.yaml")
    scope_semantic_attestation_v2 = subparsers.add_parser("scope-semantic-attestation-v2", help="Validate reviewed existing Scope candidates into a non-releasing v2 semantic evidence artifact")
    scope_semantic_attestation_v2.add_argument("--reaction-topology", type=Path, required=True)
    scope_semantic_attestation_v2.add_argument("--chemical-semantics", type=Path, required=True)
    scope_semantic_attestation_v2.add_argument("--template-role-resolution", type=Path, required=True)
    scope_semantic_attestation_v2.add_argument("--scope-cards", type=Path, required=True)
    scope_semantic_attestation_v2.add_argument("--review-choices", type=Path, required=True)
    scope_semantic_attestation_v2.add_argument("--output-root", type=Path, default=project_root()/"runs")
    scope_semantic_attestation_v2.add_argument("--run-id", default=None)
    scope_semantic_attestation_v2.add_argument("--config", type=Path, default=project_root()/"config"/"default.yaml")
    scope_card_result_bindings_v2 = subparsers.add_parser("scope-card-result-bindings-v2", help="Resolve only declared ScopeCard/result-line bindings using strict v2 geometry and one-to-one evidence")
    scope_card_result_bindings_v2.add_argument("--scope-cards", type=Path, required=True)
    scope_card_result_bindings_v2.add_argument("--structure-segments", type=Path, default=None, help="Optional existing public structure_segments projection used only to validate local ScopeCard geometry; never runs detection or alters legacy ScopeCards")
    scope_card_result_bindings_v2.add_argument("--output-root", type=Path, default=project_root()/"runs")
    scope_card_result_bindings_v2.add_argument("--run-id", default=None)
    scope_card_result_bindings_v2.add_argument("--config", type=Path, default=project_root()/"config"/"default.yaml")
    scope_semantics_v2 = subparsers.add_parser("scope-semantics-v2", help="Create isolated v2 Scope semantics from explicit topology, semantic, physical-arrow, template-role, ScopeCard, and optional reviewed candidate evidence")
    scope_semantics_v2.add_argument("--reaction-topology", type=Path, required=True)
    scope_semantics_v2.add_argument("--chemical-semantics", type=Path, required=True)
    scope_semantics_v2.add_argument("--template-role-resolution", type=Path, required=True)
    scope_semantics_v2.add_argument("--physical-arrow-resolution", type=Path, required=True)
    scope_semantics_v2.add_argument("--scope-cards", type=Path, required=True)
    scope_semantics_v2.add_argument("--curated-scope-semantic-evidence-v2", type=Path, default=None)
    scope_semantics_v2.add_argument("--scope-card-result-bindings-v2", type=Path, default=None)
    scope_semantics_v2.add_argument("--output-root", type=Path, default=project_root()/"runs")
    scope_semantics_v2.add_argument("--run-id", default=None)
    scope_semantics_v2.add_argument("--config", type=Path, default=project_root()/"config"/"default.yaml")
    binding_v2 = subparsers.add_parser("multimodal-binding-v2", help="Resolve one-to-one Scope v2 multimodal bindings from existing public checkpoints only")
    binding_v2.add_argument("--scope-semantics-v2", type=Path, required=True); binding_v2.add_argument("--scope-cards", type=Path, required=True); binding_v2.add_argument("--structure-confirmation-fingerprints", type=Path, required=True); binding_v2.add_argument("--confirmed-structure-pool", type=Path, required=True); binding_v2.add_argument("--output-root", type=Path, default=project_root()/"runs"); binding_v2.add_argument("--run-id", default=None); binding_v2.add_argument("--config", type=Path, default=project_root()/"config"/"default.yaml")
    scope_expand_v2 = subparsers.add_parser("scope-expand-v2", help="Expand only explicit v2 Scope memberships into non-releasing v2 pair tasks")
    scope_expand_v2.add_argument("--scope-semantics-v2", type=Path, required=True); scope_expand_v2.add_argument("--multimodal-binding-resolution-v2", type=Path, required=True); scope_expand_v2.add_argument("--output-root", type=Path, default=project_root()/"runs"); scope_expand_v2.add_argument("--run-id", default=None); scope_expand_v2.add_argument("--config", type=Path, default=project_root()/"config"/"default.yaml")
    build_instances_v2 = subparsers.add_parser("build-reaction-instances-v2", help="Build v2 Scope instances with controlled RDKit inverse provenance; release remains disabled by default")
    build_instances_v2.add_argument("--pair-tasks-v2", type=Path, required=True); build_instances_v2.add_argument("--confirmed-structure-pool", type=Path, required=True); build_instances_v2.add_argument("--rdkit-command-json", default=None); build_instances_v2.add_argument("--rdkit-timeout", type=int, default=60); build_instances_v2.add_argument("--migration-complete", action="store_true"); build_instances_v2.add_argument("--output-root", type=Path, default=project_root()/"runs"); build_instances_v2.add_argument("--run-id", default=None); build_instances_v2.add_argument("--config", type=Path, default=project_root()/"config"/"default.yaml")
    scope_csv_v2 = subparsers.add_parser("export-scope-csv-v2", help="Write formal v2 instances and PARTIAL_REACTION_VERIFIED rows to separate CSV exits")
    scope_csv_v2.add_argument("--reaction-instances-v2", type=Path, required=True); scope_csv_v2.add_argument("--output-root", type=Path, default=project_root()/"runs"); scope_csv_v2.add_argument("--run-id", default=None); scope_csv_v2.add_argument("--config", type=Path, default=project_root()/"config"/"default.yaml")
    codex_direct_delivery = subparsers.add_parser("codex-direct-delivery", help="Emit a user-authorized, hash-scoped non-formal Codex direct-delivery CSV")
    codex_direct_delivery.add_argument("--decisions", type=Path, required=True)
    codex_direct_delivery.add_argument("--source-pdf", type=Path, required=True)
    codex_direct_delivery.add_argument("--release-policy", type=Path, default=project_root()/"config"/"release_policy.yaml")
    codex_direct_delivery.add_argument(
        "--condition-structuring",
        type=Path,
        default=None,
        help="Optional canonical condition_structuring artifact; bound by reaction_id and source-record SHA-256",
    )
    codex_direct_delivery.add_argument("--output-root", type=Path, default=project_root()/"runs")
    codex_direct_delivery.add_argument("--run-id", default=None)
    codex_direct_delivery.add_argument("--config", type=Path, default=project_root()/"config"/"default.yaml")

    codex_direct_ocsr = subparsers.add_parser(
        "codex-direct-ocsr",
        help="Collect raw MolScribe candidates for a hash-authorized non-formal Codex direct-delivery audit",
    )
    codex_direct_ocsr.add_argument("--document-id", required=True)
    codex_direct_ocsr.add_argument("--source-pdf", type=Path, required=True)
    codex_direct_ocsr.add_argument("--release-policy", type=Path, default=project_root()/"config"/"release_policy.yaml")
    codex_direct_ocsr.add_argument("--structure-segments", type=Path, required=True)
    codex_direct_ocsr.add_argument("--figures", required=True, help="Comma-separated public Figure block IDs")
    codex_direct_ocsr.add_argument("--segments", default=None, help="Optional comma-separated segment IDs for a bounded direct OCSR sample")
    codex_direct_ocsr.add_argument("--molscribe-worker-command-json", required=True, help="JSON command for the persistent local MolScribe JSONL worker")
    codex_direct_ocsr.add_argument("--molscribe-checkpoint", type=Path, required=True)
    codex_direct_ocsr.add_argument("--model-timeout", type=int, default=180)
    codex_direct_ocsr.add_argument("--molscribe-worker-startup-timeout", type=int, default=180)
    codex_direct_ocsr.add_argument("--output-root", type=Path, default=project_root()/"runs")
    codex_direct_ocsr.add_argument("--run-id", default=None)
    codex_direct_ocsr.add_argument("--config", type=Path, default=project_root()/"config"/"default.yaml")

    series = subparsers.add_parser(
        "series-reactions",
        help="Infer non-releasing substrate-scope pairs only from scope semantics and a pinned RDKit template delta",
    )
    series.add_argument("--document-layout", type=Path, required=True)
    series.add_argument("--chemical-semantics", type=Path, required=True)
    series.add_argument("--reaction-topology", type=Path, required=True)
    series.add_argument("--figure-labels", type=Path, required=True)
    series.add_argument("--scope-semantics", type=Path, required=True, help="Public ScopeSemanticResolver artifact; direct Caption-to-role inference is forbidden")
    series.add_argument("--validated-structures", type=Path, default=None, help="Optional public RDKit-validation artifact; no structure is inferred when omitted")
    series.add_argument("--rdkit-command-json", default=None, help="JSON array for the pinned RDKit series-delta JSON worker")
    series.add_argument("--rdkit-timeout", type=int, default=60)
    series.add_argument("--figures", default=None, help="Optional comma-separated Figure IDs for bounded resolution")
    series.add_argument("--output-root", type=Path, default=project_root() / "runs")
    series.add_argument("--run-id", default=None)
    series.add_argument("--config", type=Path, default=project_root() / "config" / "default.yaml")

    segments = subparsers.add_parser(
        "structure-segments",
        help="Run DECIMER-Image-Segmentation on public Figure assets and archive crop candidates",
    )
    segments.add_argument("--document-layout", type=Path, required=True)
    segments.add_argument("--reaction-topology", type=Path, required=True)
    segments.add_argument("--multimodal-mapping", type=Path, required=True)
    segments.add_argument("--reaction-scene", type=Path, default=None, help="Public reaction_scene.json; enables semantics-first figure/object routing before segmentation")
    segments.add_argument("--ai-scene-plan", type=Path, default=None, help="Optional public ai_scene_plan.json; uses only AI-proposed instance geometry, never AI chemistry or release fields")
    segments.add_argument("--no-prefer-ai-scene-plan", action="store_false", dest="prefer_ai_scene_plan", default=True, help="When an AI scene plan is supplied, fall back to DECIMER instead of failing closed for an unplanned Figure")
    segments.add_argument("--output-root", type=Path, default=project_root() / "runs")
    segments.add_argument("--run-id", default=None)
    segments.add_argument("--config", type=Path, default=project_root() / "config" / "default.yaml")
    segments.add_argument("--figures", default=None, help="Optional comma-separated Figure block IDs for a bounded re-run")
    segments.add_argument("--no-visualization", action="store_true")
    segments.add_argument("--decimer-runtime-manifest", type=Path, default=None, help="Immutable runtime manifest required for every configured DECIMER backend")
    segments.add_argument("--decimer-worker-command-json", default=None, help="JSON array for one persistent UTF-8 DECIMER-Image-Segmentation JSONL worker; the bundled runner command must include --serve")
    segments.add_argument("--decimer-worker-model-path", action="append", type=Path, default=[], help="Pinned DECIMER segmentation weight file or model directory; repeat for every model asset loaded by the persistent worker")
    segments.add_argument("--decimer-worker-startup-timeout", type=int, default=360, help="Bounded cold-start timeout for the persistent DECIMER segmentation worker")
    segments.add_argument("--decimer-worker-inference-timeout", type=int, default=300, help="Bounded per-Figure inference timeout for the persistent DECIMER segmentation worker")
    segments.add_argument("--allow-one-shot-decimer-compatibility", action="store_true", help="Explicitly allow the legacy per-Figure DECIMER command for compatibility diagnostics; production model runs must use the persistent worker")
    segments.add_argument(
        "--decimer-command",
        nargs=argparse.REMAINDER,
        default=(),
        help="Legacy compatibility-only DECIMER segmentation runner. Requires --allow-one-shot-decimer-compatibility; it must be the final CLI option and receives Figure JSON via stdin.",
    )

    crop_qc = subparsers.add_parser("crop-qc", help="Run deterministic crop quality gates over structure_segments.json")
    crop_qc.add_argument("--structure-segments", type=Path, required=True)
    crop_qc.add_argument("--figure-labels", type=Path, default=None, help="Optional explicit FigureLabelResolver artifact used only to establish crop-to-label geometry")
    crop_qc.add_argument("--scope-cards", type=Path, default=None, help="Optional explicit ScopeCard artifact used only to establish unique crop-to-result-line geometry")
    crop_qc.add_argument("--scope-card-result-bindings-v2", type=Path, default=None, help="Optional non-releasing v2 ScopeCard/result-line binding artifact used only to establish unique crop-to-result-line geometry")
    crop_qc.add_argument("--reaction-scene", type=Path, default=None, help="Optional public reaction_scene.json; blocks OCSR if an old segment set contains non-eligible visual scenes")
    crop_qc.add_argument("--bound-scope-segments-only", action="store_true", help="Process only segments with one unique RESULT_LINE_BOUND v2 ScopeCard binding; this selects OCSR candidates but never releases structures")
    crop_qc.add_argument("--output-root", type=Path, default=project_root() / "runs")
    crop_qc.add_argument("--run-id", default=None)
    crop_qc.add_argument("--config", type=Path, default=project_root() / "config" / "default.yaml")
    crop_qc.add_argument("--segments", default=None, help="Optional comma-separated segment IDs for a bounded re-run")

    ocsr = subparsers.add_parser(
        "ocsr-candidates",
        help="Generate raw MolScribe candidates from crop-QC-approved structure crops; deterministic risks route to human review",
    )
    ocsr.add_argument("--structure-segments", type=Path, required=True, help="Public structure_segments.json only")
    ocsr.add_argument("--crop-qc", type=Path, required=True, help="Public crop_qc.json only")
    ocsr.add_argument("--output-root", type=Path, default=project_root() / "runs")
    ocsr.add_argument("--run-id", default=None)
    ocsr.add_argument("--config", type=Path, default=project_root() / "config" / "default.yaml")
    ocsr.add_argument("--segments", default=None, help="Optional comma-separated segment IDs for a bounded re-run")
    ocsr.add_argument(
        "--smoke-segment",
        default=None,
        help="Run this segment first inside the same unified OCSR task; continue to the remaining selected crops only when MolScribe returns a candidate",
    )
    ocsr.add_argument("--molscribe-worker-command-json", default=None, help="JSON array for the required persistent MolScribe UTF-8 JSONL worker; one checkpoint load per OCSR task")
    ocsr.add_argument("--molscribe-worker-startup-timeout", type=int, default=None, help="Bounded MolScribe worker cold-start timeout; defaults to --model-timeout")
    ocsr.add_argument("--molscribe-checkpoint", type=Path, default=None)
    ocsr.add_argument("--high-res-source-pdf", type=Path, default=None, help="Original PDF used for deterministic, policy-bounded local adaptive rendering before persistent MolScribe inference")
    ocsr.add_argument("--molscribe-version", default=None)
    ocsr.add_argument("--molscribe-variants", default="RGB,GRAY,DENOISE")
    ocsr.add_argument("--mode", choices=("molscribe_only_with_human_review",), default=None, help="Fixed production OCSR policy; defaults to config ocsr.mode")
    ocsr.add_argument("--molscribe-confidence-threshold", type=float, default=None, help="Mark every-low-confidence MolScribe result for human review")
    ocsr.add_argument("--escalation-from", type=Path, default=None, help="Prior public audit artifact whose explicit risk facts must route to human review; it cannot schedule another OCSR model")
    ocsr.add_argument("--model-timeout", type=int, default=180)
    ocsr.add_argument("--retries", type=int, choices=(0, 1), default=1)
    ocsr.add_argument("--max-workers", type=int, default=1)
    ocsr.add_argument("--no-model-parallel", action="store_true")

    decimer_smoke = subparsers.add_parser(
        "decimer-transformer-smoke",
        help="Legacy diagnostic only: run DECIMER Image Transformer on bounded crops; it is not part of production OCSR",
    )
    decimer_smoke.add_argument("--crops", required=True, help="Comma-separated clean single-structure crop paths; normally template 1, template 2, and product 2a")
    decimer_smoke.add_argument("--backend-endpoint", default=None, help="Existing localhost DECIMER Transformer endpoint")
    decimer_smoke.add_argument("--backend-command-json", default=None, help="JSON array for the persistent DECIMER Transformer worker")
    decimer_smoke.add_argument("--backend-port", type=int, default=18102)
    decimer_smoke.add_argument("--model-root", type=Path, required=True, help="Direct standard DECIMER_model SavedModel directory")
    decimer_smoke.add_argument("--handdrawn-model-root", type=Path, required=True, help="Direct DECIMER_HandDrawn_model SavedModel directory")
    decimer_smoke.add_argument("--device", default="cpu")
    decimer_smoke.add_argument("--timeout", type=int, default=180)
    decimer_smoke.add_argument("--startup-timeout", type=int, default=360, help="Bounded DECIMER SavedModel cold-start timeout")
    decimer_smoke.add_argument("--output", type=Path, required=True, help="Hash-bound JSON smoke proof; this is not an OCSR candidate artifact")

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
    arbitration.add_argument("--reaction-topology", type=Path, default=None, help="Optional topology context; never required for structure arbitration")
    arbitration.add_argument("--multimodal-mapping", type=Path, default=None, help="Optional mapping context; never required for structure arbitration")
    arbitration.add_argument("--reaction-scene", type=Path, default=None, help="Optional public reaction_scene.json; gates AI recovery and keeps Scope Markush templates non-definite")
    arbitration.add_argument("--symbol-definitions", type=Path, default=None, help="Optional public symbol_definitions.json; unresolved symbol evidence blocks formal release")
    arbitration.add_argument("--symbol-observations", type=Path, default=None, help="Optional public symbol_observations.json; raw visual ambiguity directly blocks formal release")
    arbitration.add_argument("--output-root", type=Path, default=project_root() / "runs")
    arbitration.add_argument("--run-id", default=None)
    arbitration.add_argument("--config", type=Path, default=project_root() / "config" / "default.yaml")
    arbitration.add_argument("--segments", default=None, help="Optional comma-separated segment IDs for a bounded arbitration run")
    arbitration.add_argument("--rdkit-python", type=Path, default=None, help="Pinned Python executable that imports RDKit")
    arbitration.add_argument("--rdkit-command-json", default=None, help="Optional JSON array for a pinned RDKit JSON stdin/stdout runner")
    arbitration.add_argument("--rdkit-timeout", type=int, default=60)
    arbitration.add_argument("--ai-review-decisions", type=Path, default=None, help="Legacy external audit JSON. It never releases or repairs a SMILES; use structure-state-machine Generator/Reviewer receipts for new work.")
    arbitration.add_argument("--allow-ai-vision-repair-after-visual-mismatch", action="store_true", help="Deprecated and rejected: AI generation is permitted only after deterministic program validation fails.")
    arbitration.add_argument("--ai-review-receipt", type=Path, action="append", dest="ai_review_receipts", default=[], help="Accepted immutable AI proposal receipt from ai-vision-proposal-import; repeat for a bounded batch")
    arbitration.add_argument("--backrender-review-decisions", type=Path, default=None, help="Independent second-review JSON with mandatory check table")
    arbitration.add_argument("--no-review-images", action="store_true")

    validation = subparsers.add_parser(
        "rdkit-validate",
        help="Validate arbitration-selected structures; optional topology inputs enable a separate reaction comparison",
    )
    validation.add_argument("--resolved-structures", type=Path, required=True, help="Public resolved_structures.json from structure-arbitrate")
    validation.add_argument("--reaction-topology", type=Path, default=None, help="Optional, used only for reaction-level RDKit comparison")
    validation.add_argument("--multimodal-mapping", type=Path, default=None, help="Optional, used only for reaction-level RDKit comparison")
    validation.add_argument("--chemical-semantics", type=Path, default=None, help="Optional, used only for reaction-level RDKit comparison")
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
    visual_review.add_argument("--paper-evidence-index", type=Path, required=True, help="Public paper_evidence_index.json with label-bound main-text/table/caption/SI evidence for the blind structural audit")
    visual_review.add_argument("--ocsr-candidates", type=Path, default=None, help="Optional current OCSR candidate artifact; enables source-coordinate graph audit before AI review")
    visual_review.add_argument("--structure-abbreviation-registry", type=Path, default=project_root() / "config" / "structure_abbreviation_registry.json", help="Versioned abbreviation-registry config used only by the source-graph audit")
    visual_review.add_argument("--ai-vision-abbreviation-registry", type=Path, default=project_root() / "config" / "ai_vision_proposal_abbreviations.json", help="Fixed visible-abbreviation registry supplied only as a blind depiction-equivalence reference")
    visual_review.add_argument("--symbol-definitions", type=Path, default=None)
    visual_review.add_argument("--rdkit-python", type=Path, default=None, help="Pinned Python executable used solely for RDKit 2D rendering")
    visual_review.add_argument("--rdkit-render-command-json", default=None, help="Optional JSON stdin/stdout command for the pinned RDKit render worker")
    visual_review.add_argument("--visual-review-command-json", default=None, help="JSON array for an independent multimodal reviewer; it receives a blinded review bundle only")
    visual_review.add_argument(
        "--openai-visual-reviewer",
        action="store_true",
        help="Use the bundled OpenAI Responses API blind-review worker. Requires CHEM_VISUAL_REVIEW_OPENAI_API_KEY (or OPENAI_API_KEY); model and base URL remain environment-configured.",
    )
    visual_review.add_argument(
        "--file-review-receipt",
        type=Path,
        action="append",
        dest="file_review_receipts",
        default=[],
        help="Accepted file-review receipt from visual-review-import; repeat for a hash-bound batch of blinded bundles",
    )
    visual_review.add_argument("--rdkit-timeout", type=int, default=60)
    visual_review.add_argument("--review-timeout", type=int, default=180)
    visual_review.add_argument("--programmatic-connectivity-audit", action="store_true", help="Record deterministic non-release candidate QA when visual connectivity evidence is absent; does not relax stereo, Reaction Graph, or CSV gates")
    visual_review.add_argument("--structures", default=None, help="Optional comma-separated structure IDs")
    visual_review.add_argument("--output-root", type=Path, default=project_root() / "runs")
    visual_review.add_argument("--run-id", default=None)
    visual_review.add_argument("--config", type=Path, default=project_root() / "config" / "default.yaml")

    structure_identity = subparsers.add_parser(
        "structure-identity",
        help="Build a non-releasing ConfirmedStructurePool from Crop QC, genuine OCSR, RDKit and blind visual evidence; topology is optional context only",
    )
    structure_identity.add_argument("--crop-qc", type=Path, required=True)
    structure_identity.add_argument("--structure-segments", type=Path, required=True)
    structure_identity.add_argument("--ocsr-candidates", type=Path, required=True)
    structure_identity.add_argument(
        "--generator-candidate-store",
        type=Path,
        default=None,
        help="Optional hash-bound Generator/LOCAL_REPAIR candidate store from generator-candidate-import; candidates still require RDKit, backrender, stereo and independent review",
    )
    structure_identity.add_argument("--resolved-structures", type=Path, required=True)
    structure_identity.add_argument("--validated-structures", type=Path, required=True)
    structure_identity.add_argument("--visual-structure-review", type=Path, required=True)
    structure_identity.add_argument("--stereo-evidence", type=Path, default=None)
    structure_identity.add_argument("--structure-label-mapping", type=Path, default=None)
    structure_identity.add_argument("--multimodal-mapping", type=Path, default=None)
    structure_identity.add_argument("--prior-confirmation-fingerprints", type=Path, default=None)
    structure_identity.add_argument("--migration-mode", action="store_true", help="Read historical artifacts only; missing provenance remains review-required and is never invented")
    structure_identity.add_argument("--structures", default=None, help="Optional comma-separated structure IDs")
    structure_identity.add_argument("--output-root", type=Path, default=project_root() / "runs")
    structure_identity.add_argument("--run-id", default=None)
    structure_identity.add_argument("--config", type=Path, default=project_root() / "config" / "default.yaml")

    stereo_evidence = subparsers.add_parser(
        "stereo-evidence",
        help="Retrieve label-bound stereochemical evidence and audit a frozen selected SMILES without changing it",
    )
    stereo_evidence.add_argument("--document-layout", type=Path, required=True, help="Public document_layout.json")
    stereo_evidence.add_argument("--chemical-semantics", type=Path, required=True, help="Public chemical_semantics.json")
    stereo_evidence.add_argument("--multimodal-mapping", type=Path, required=True, help="Public multimodal_mapping.json")
    stereo_evidence.add_argument("--resolved-structures", type=Path, required=True, help="Public resolved_structures.json")
    stereo_evidence.add_argument("--validated-structures", type=Path, required=True, help="Public validated_structures.json")
    stereo_evidence.add_argument("--visual-structure-review", type=Path, required=True, help="Public visual_structure_review.json")
    stereo_evidence.add_argument("--reaction-topology", type=Path, required=True, help="Public reaction_topology.json; used only for label/event evidence binding")
    stereo_evidence.add_argument("--scope-semantics", type=Path, default=None, help="Optional public scope_semantics.json used only to recover an already-bound compound label")
    stereo_evidence.add_argument("--si-layout", type=Path, action="append", default=[], help="Optional public SI document_layout.json; repeat for each SI")
    stereo_evidence.add_argument("--si-text", type=Path, action="append", default=[], help="Optional public SI text/JSON evidence; repeat for each source")
    stereo_evidence.add_argument("--rdkit-python", type=Path, default=None, help="Pinned Python executable used solely for CIP/EZ audit and stereo render")
    stereo_evidence.add_argument("--rdkit-audit-command-json", default=None, help="Optional JSON array for the pinned RDKit stereo-audit worker")
    stereo_evidence.add_argument("--rdkit-timeout", type=int, default=60)
    stereo_evidence.add_argument("--structures", default=None, help="Optional comma-separated structure IDs")
    stereo_evidence.add_argument("--allow-connectivity-only-graph", action="store_true", help="Emit a non-isomeric connectivity-only release recommendation when dataset policy permits it")
    stereo_evidence.add_argument("--output-root", type=Path, default=project_root() / "runs")
    stereo_evidence.add_argument("--run-id", default=None)
    stereo_evidence.add_argument("--config", type=Path, default=project_root() / "config" / "default.yaml")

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

    proposal_export = subparsers.add_parser(
        "ai-vision-proposal-export",
        help="Export every OCSR-failure AI proposal request from structure-arbitrate into portable CV packages",
    )
    proposal_export.add_argument("--review-queue", type=Path, required=True, help="review_queue.json emitted by structure-arbitrate")
    proposal_export.add_argument("--package-root", type=Path, required=True, help="New request packages are created below this queue root")

    proposal_import = subparsers.add_parser(
        "ai-vision-proposal-import",
        help="Validate one AI proposal response and create an immutable hash-bound receipt",
    )
    proposal_import.add_argument("--package-dir", type=Path, required=True, help="Package created by ai-vision-proposal-export")
    proposal_import.add_argument("--response", type=Path, required=True, help="Completed AI proposal response JSON")
    proposal_import.add_argument("--receipt", type=Path, required=True, help="New accepted receipt JSON destination")
    proposal_import.add_argument("--registry", type=Path, required=True, help="Persistent AI proposal import registry")

    graph = subparsers.add_parser(
        "reaction-graph",
        help="Build the evidence-gated bipartite Reaction Graph; this command never exports CSV",
    )
    state_machine = subparsers.add_parser(
        "structure-state-machine",
        help="Run the fail-closed MolScribe→program checks→AI recovery→universal-review state machine",
    )
    state_machine.add_argument("--crop-qc", type=Path, required=True)
    state_machine.add_argument("--ocsr-candidates", type=Path, required=True)
    state_machine.add_argument("--resolved-structures", type=Path, required=True)
    state_machine.add_argument("--validated-structures", type=Path, required=True)
    state_machine.add_argument("--visual-structure-review", type=Path, required=True)
    state_machine.add_argument("--stereo-evidence", type=Path, required=True)
    state_machine.add_argument("--candidate-evidence", type=Path, default=None)
    state_machine.add_argument("--structure-identity", type=Path, default=None, help="Confirmed structure identity pool; required to pass cross-page identity")
    state_machine.add_argument("--generator-receipts", type=Path, default=None, help="Hash-bound AI Generator responses; candidates remain blocked until resolver and validator re-run")
    state_machine.add_argument("--reviewer-receipts", type=Path, default=None, help="Hash-bound blind Universal Reviewer responses")
    state_machine.add_argument("--reviewer-dispatch-manifest", type=Path, default=None, help="Hash-bound ASCII-safe Reviewer dispatch manifest emitted by reviewer-request-preflight")
    state_machine.add_argument("--prior-state-machine", type=Path, default=None, help="Previous state-machine artifact, used only for deterministic retry counters and history")
    state_machine.add_argument("--structure-delta", type=Path, default=None, help="Optional StructureDeltaValidator artifact; supplied facts become field-level release gates")
    state_machine.add_argument("--reaction-atom-mapping", type=Path, default=None, help="Optional ReactionAtomMappingValidator artifact; supplied facts become reaction and role release gates")
    state_machine.add_argument("--source-evidence-recovery", type=Path, default=None, help="Optional current hash-bound source-only Codex recovery bundle; facts are exposed to the independent Reviewer but never release a structure")
    state_machine.add_argument(
        "--rdkit-python",
        type=Path,
        default=None,
        help="Pinned Python executable required to materialize Reviewer STEREO_CIP_TARGETS repairs",
    )
    state_machine.add_argument("--rdkit-timeout", type=int, default=60)
    state_machine.add_argument("--output-root", type=Path, default=project_root() / "runs")
    state_machine.add_argument("--run-id", default=None)
    state_machine.add_argument("--config", type=Path, default=project_root() / "config" / "default.yaml")
    generator_import = subparsers.add_parser(
        "generator-candidate-import",
        help="Hash-validate Generator receipts, archive one to three candidates, and deterministically reinsert only unambiguous candidates",
    )
    generator_import.add_argument("--resolved-structures", type=Path, required=True)
    generator_import.add_argument("--structure-state-machine", type=Path, required=True)
    generator_import.add_argument("--generator-requests", type=Path, required=True, help="Generator request bundle JSON or immutable request directory")
    generator_import.add_argument("--generator-receipts", type=Path, required=True)
    generator_import.add_argument("--rdkit-python", type=Path, required=True)
    generator_import.add_argument("--rdkit-timeout", type=int, default=60)
    generator_import.add_argument("--output-root", type=Path, default=project_root() / "runs")
    generator_import.add_argument("--run-id", default=None)
    generator_import.add_argument("--config", type=Path, default=project_root() / "config" / "default.yaml")
    local_repair_import = subparsers.add_parser(
        "local-repair-candidate-import",
        help="Insert a program-materialized Reviewer repair as a raw LOCAL_REPAIR candidate before complete revalidation",
    )
    local_repair_import.add_argument("--resolved-structures", type=Path, required=True)
    local_repair_import.add_argument("--structure-state-machine", type=Path, required=True)
    local_repair_import.add_argument("--reviewer-requests", type=Path, required=True)
    local_repair_import.add_argument("--rdkit-python", type=Path, required=True)
    local_repair_import.add_argument("--rdkit-timeout", type=int, default=60)
    local_repair_import.add_argument("--output-root", type=Path, default=project_root() / "runs")
    local_repair_import.add_argument("--run-id", default=None)
    local_repair_import.add_argument("--config", type=Path, default=project_root() / "config" / "default.yaml")
    structure_delta = subparsers.add_parser(
        "structure-delta-validate",
        help="Calculate objective structure features and compare them with source-bound name/SI constraints",
    )
    structure_delta.add_argument("--resolved-structures", type=Path, required=True)
    structure_delta.add_argument("--candidate-evidence", type=Path, default=None)
    structure_delta.add_argument("--rdkit-python", type=Path, required=True)
    structure_delta.add_argument("--rdkit-timeout", type=int, default=60)
    structure_delta.add_argument("--output-root", type=Path, default=project_root() / "runs")
    structure_delta.add_argument("--run-id", default=None)
    structure_delta.add_argument("--config", type=Path, default=project_root() / "config" / "default.yaml")
    reaction_mapping = subparsers.add_parser(
        "reaction-atom-mapping-validate",
        help="Run role-aware RDKit MCS mapping and report bond, fragment and stereo changes",
    )
    reaction_mapping.add_argument("--reactions", type=Path, required=True)
    reaction_mapping.add_argument("--minimum-mapped-atom-ratio", type=float, default=0.45)
    reaction_mapping.add_argument("--mcs-timeout", type=int, default=15)
    reaction_mapping.add_argument("--rdkit-python", type=Path, required=True)
    reaction_mapping.add_argument("--rdkit-timeout", type=int, default=60)
    reaction_mapping.add_argument("--output-root", type=Path, default=project_root() / "runs")
    reaction_mapping.add_argument("--run-id", default=None)
    reaction_mapping.add_argument("--config", type=Path, default=project_root() / "config" / "default.yaml")
    coverage_audit = subparsers.add_parser(
        "coverage-audit",
        help="Count evidence-bound discovered, extracted, validated and formally released records by class",
    )
    coverage_audit.add_argument("--target-inventory", type=Path, required=True)
    coverage_audit.add_argument("--extraction-records", type=Path, required=True)
    coverage_audit.add_argument("--structure-state-machine", type=Path, default=None)
    coverage_audit.add_argument("--output-root", type=Path, default=project_root() / "runs")
    coverage_audit.add_argument("--run-id", default=None)
    coverage_audit.add_argument("--config", type=Path, default=project_root() / "config" / "default.yaml")

    condition_observations = subparsers.add_parser(
        "condition-observations-import",
        help="Bind a reviewed condition manifest to reaction-record and source-PDF hashes",
    )
    condition_observations.add_argument("--manifest", type=Path, required=True)
    condition_observations.add_argument(
        "--reaction-records", type=Path, required=True
    )
    condition_observations.add_argument("--source-pdf", type=Path, required=True)
    condition_observations.add_argument(
        "--output-root",
        type=Path,
        default=project_root() / "runs",
    )
    condition_observations.add_argument("--run-id", default=None)
    condition_observations.add_argument(
        "--config",
        type=Path,
        default=project_root() / "config" / "default.yaml",
    )

    condition_structuring = subparsers.add_parser(
        "condition-structure",
        help="Compile hash-bound field observations into per-reaction conditions and separate optimization records",
    )
    condition_structuring.add_argument(
        "--condition-observations",
        type=Path,
        required=True,
        help="Canonical chem_workflow.condition_observations artifact envelope",
    )
    condition_structuring.add_argument(
        "--output-root",
        type=Path,
        default=project_root() / "runs",
    )
    condition_structuring.add_argument("--run-id", default=None)
    condition_structuring.add_argument(
        "--config",
        type=Path,
        default=project_root() / "config" / "default.yaml",
    )
    receipt_bundle = subparsers.add_parser(
        "reviewer-receipt-bundle",
        help="Validate isolated Universal Reviewer receipts and bundle only current hash-bound responses",
    )
    receipt_bundle.add_argument("--request-dir", type=Path, required=True)
    receipt_bundle.add_argument("--receipt-dir", type=Path, required=True)
    receipt_bundle.add_argument("--output", type=Path, required=True)
    request_preflight = subparsers.add_parser(
        "reviewer-request-preflight",
        help="Validate all blinded Reviewer requests and create hash-bound ASCII-safe dispatch packages",
    )
    request_preflight.add_argument("--request-dir", type=Path, required=True)
    request_preflight.add_argument("--staging-root", type=Path, required=True)
    request_preflight.add_argument("--output-manifest", type=Path, required=True)
    recovery_plan = subparsers.add_parser(
        "source-evidence-recovery-plan",
        help="Create source-only Codex recovery requests for structures blocked by missing semantic evidence",
    )
    recovery_plan.add_argument("--structure-state-machine", type=Path, required=True)
    recovery_plan.add_argument("--main-article", type=Path, action="append", default=[])
    recovery_plan.add_argument("--supporting-information", type=Path, action="append", default=[])
    recovery_plan.add_argument("--source-context", type=Path, action="append", default=[])
    recovery_plan.add_argument("--output-root", type=Path, default=project_root() / "runs")
    recovery_plan.add_argument("--run-id", default=None)
    recovery_plan.add_argument("--config", type=Path, default=project_root() / "config" / "default.yaml")
    recovery_bundle = subparsers.add_parser(
        "source-evidence-recovery-receipt-bundle",
        help="Validate source-only Codex recovery receipts and bind them to the current request hashes",
    )
    recovery_bundle.add_argument("--requests", type=Path, required=True, help="Recovery request bundle, artifact, or immutable request directory")
    recovery_bundle.add_argument("--receipt-dir", type=Path, required=True)
    recovery_bundle.add_argument("--output", type=Path, required=True)
    graph.add_argument("--validated-structures", type=Path, required=True)
    graph.add_argument("--validated-reactions", type=Path, required=True)
    graph.add_argument("--visual-reviews", type=Path, required=True)
    graph.add_argument("--resolved-structures", type=Path, required=True)
    graph.add_argument("--confirmed-structure-pool", type=Path, required=True, help="ConfirmedStructurePool from structure-identity; graph rejects identities absent from this pool")
    graph.add_argument("--reaction-topology", type=Path, required=True)
    graph.add_argument("--multimodal-mapping", type=Path, required=True)
    graph.add_argument("--chemical-semantics", type=Path, required=True)
    graph.add_argument("--document-layout", type=Path, default=None, help="Optional public document_layout artifact used only for uniquely evidenced DOI metadata")
    graph.add_argument("--entity-registry-config", type=Path, default=project_root() / "config" / "entity_registry.yaml", help="Controlled DOI-bound external structure registry; unbound names remain text-only evidence")
    graph.add_argument("--stereo-evidence", type=Path, required=True, help="Public stereo_evidence.json; this is the sole formal stereo-release authority")
    graph.add_argument("--symbol-definitions", type=Path, default=None)
    graph.add_argument("--reaction-instances", type=Path, default=None, help="Optional reaction_instances_v2.json only; Graph rejects v1 or mixed Scope instance artifacts")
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
    aho.add_argument("--reference-csv", type=Path, default=None, help="Optional external CSV; if supplied, its header must exactly match the frozen AHO output contract")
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

    entities = subparsers.add_parser("entity-registry-validate", help="Validate controlled DOI-bound ligand, catalyst, solvent, and additive references without generating structures")
    entities.add_argument("--config", type=Path, default=project_root() / "config" / "entity_registry.yaml")
    entities.add_argument("--output-root", type=Path, default=project_root() / "runs")
    entities.add_argument("--run-id", default=None)

    entity_lookup = subparsers.add_parser("entity-registry-lookup", help="Exact DOI-bound entity lookup; no binding means no SMILES")
    entity_lookup.add_argument("--config", type=Path, default=project_root() / "config" / "entity_registry.yaml")
    entity_lookup.add_argument("--name", required=True)
    entity_lookup.add_argument("--doi", required=True)
    entity_lookup.add_argument("--entity-type", choices=("LIGAND", "CATALYST", "SOLVENT", "ADDITIVE"), default=None)

    component_smoke = subparsers.add_parser("structure-crop-real-smoke", help="TEST-ONLY real single-crop OCSR/RDKit/visual/stereo component smoke; never writes production artifacts")
    component_smoke.add_argument("--crop", type=Path, required=True)
    component_smoke.add_argument("--context-crop", type=Path, required=True)
    component_smoke.add_argument("--figure-image", type=Path, required=True)
    component_smoke.add_argument("--source-pdf", type=Path, default=None, help="Recorded only for test-only diagnostics; adaptive recropping requires the production segment/mask evidence")
    component_smoke.add_argument("--source-page-number", type=int, default=None, help="One-based original-PDF page number for high-resolution recropping")
    component_smoke.add_argument("--compound-label", required=True)
    component_smoke.add_argument("--reaction-role", choices=("reactant", "product", "unknown"), required=True)
    component_smoke.add_argument("--config", type=Path, required=True)
    component_smoke.add_argument("--output-dir", type=Path, required=True)
    component_smoke.add_argument("--fixture-manifest", type=Path, required=True, help="Immutable smoke-package manifest; binds fixture evidence bytes")
    component_smoke.add_argument("--molscribe-command-json", required=True, help="JSON command for the real persistent MolScribe JSONL worker")
    component_smoke.add_argument("--molscribe-worker-startup-timeout", type=int, default=180)
    component_smoke.add_argument("--molscribe-checkpoint", type=Path, required=True)
    component_smoke.add_argument("--rdkit-command-json", required=True)
    component_smoke.add_argument("--rdkit-render-command-json", required=True)
    component_smoke.add_argument("--stereo-audit-command-json", required=True)
    component_smoke.add_argument("--visual-review-response", type=Path, default=None, help="Observation-only blind-review response; it may not contain SMILES/candidate/release data")
    component_smoke.add_argument("--decimer-command-json", default=None, help="Optional JSON command for a real DECIMER Image Transformer runner; invoked only after unstable/visual-mismatch evidence")
    component_smoke.add_argument("--decimer-checkpoint", type=Path, default=None)
    component_smoke.add_argument("--decimer-timeout-seconds", type=int, default=90, help="Bounded test-only timeout for the secondary real model")

    instance_smoke = subparsers.add_parser("instance-structure-real-smoke", help="TEST-ONLY batch OCSR/RDKit/back-render smoke over four delivered selected structure crops; never writes production artifacts")
    instance_smoke.add_argument("--selected-structure-crops", type=Path, required=True, help="Current SourceAwareBoxRefiner selected_structure_crops.json; exactly four CROP_QC_PASS records")
    instance_smoke.add_argument("--config", type=Path, required=True)
    instance_smoke.add_argument("--output-dir", type=Path, required=True)
    instance_smoke.add_argument("--molscribe-command-json", required=True, help="JSON command for the real persistent MolScribe JSONL worker")
    instance_smoke.add_argument("--molscribe-worker-startup-timeout", type=int, default=180)
    instance_smoke.add_argument("--molscribe-checkpoint", type=Path, required=True)
    instance_smoke.add_argument("--rdkit-command-json", required=True)
    instance_smoke.add_argument("--rdkit-render-command-json", required=True)
    instance_smoke.add_argument("--stereo-audit-command-json", required=True)
    instance_smoke.add_argument("--visual-review-response", type=Path, default=None, help="Optional observation-only blind review response, bound to crop/render SHA-256; it may not contain SMILES/candidate/release fields")

    instance_finalize = subparsers.add_parser("instance-structure-real-smoke-finalize", help="TEST-ONLY apply SHA-bound blind review to an existing instance OCSR smoke without rerunning any model")
    instance_finalize.add_argument("--selected-structure-crops", type=Path, required=True)
    instance_finalize.add_argument("--output-dir", type=Path, required=True)
    instance_finalize.add_argument("--visual-review-response", type=Path, required=True)

    for smoke_name in (*SMOKE_STAGE_PLANS, "smoke-test-matrix"):
        smoke = subparsers.add_parser(smoke_name, help="Generate a stage-registry-driven real-smoke plan and UTF-8 matrix report")
        smoke.add_argument("--package-root", type=Path, required=True)
        smoke.add_argument("--output", type=Path, required=True)
        smoke.add_argument("--status", action="append", default=[], help="Optional observed SMOKE=STATUS terminal result; repeat as needed")
        smoke.add_argument("--artifact", action="append", default=[], metavar="STAGE=PATH", help="Production-smoke preflight bindings; required stages are checked before execution")

    fixture_manifest = subparsers.add_parser("fixture-manifest-rebuild", help="Deterministically rebuild and validate the smoke fixture manifest from its actual UTF-8 config")
    fixture_manifest.add_argument("--package-root", type=Path, required=True)
    fixture_manifest.add_argument("--output", type=Path, required=True, help="Destination fixture_manifest_validation.json envelope")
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


def command_smoke_harness(args: argparse.Namespace) -> int:
    observed: dict[str, str] = {}
    for value in args.status:
        if "=" not in value:
            raise SystemExit("--status must use SMOKE=STATUS")
        name, status = value.split("=", 1)
        if name not in {*SMOKE_STAGE_PLANS, "component-structure-real-smoke"}:
            raise SystemExit(f"Unknown smoke name in --status: {name}")
        observed[name] = status
    if args.command == "production-structure-real-smoke":
        bindings = _parse_artifact_bindings(args.artifact)
        conflict = production_structure_dependency_conflict(set(bindings))
        if conflict is not None:
            atomic_write_json(args.output.resolve(), conflict)
            print(json.dumps(conflict, ensure_ascii=False, indent=2))
            return 1
    report = build_smoke_matrix(args.package_root, report_path=args.output.resolve(), observed=observed)
    if args.command != "smoke-test-matrix":
        selected = next(row for row in report["matrix"] if row["smoke"] == args.command)
        print(json.dumps(selected, ensure_ascii=False, indent=2))
        return 0 if selected["status"] in {"NOT_RUN", "PASS"} else 1
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["overall_status"] == "PASS" else 1


def command_fixture_manifest_rebuild(args: argparse.Namespace) -> int:
    validation = rebuild_fixture_manifest(args.package_root)
    status = ModuleStatus.SUCCESS if validation["validation_status"] == "PASS" else ModuleStatus.REVIEW_REQUIRED
    artifact = make_artifact(
        schema_name=FIXTURE_MANIFEST_VALIDATION_SCHEMA_NAME,
        run_id=f"fixture-manifest-{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}",
        stage_id="smoke_harness",
        status=status,
        data=validation,
        producer_module="smoke_harness",
        producer_version="smoke-harness-2.0.0",
        input_fingerprints={"manifest": sha256_file((args.package_root / "manifest.json").resolve()), "config": sha256_file((args.package_root / "config" / "smoke_test.yaml").resolve())},
        config_fingerprints={},
        model_weight_sha256={},
    )
    validate_artifact(artifact, FIXTURE_MANIFEST_VALIDATION_SCHEMA)
    atomic_write_json(args.output.resolve(), artifact)
    print(json.dumps({"status": validation["validation_status"], "manifest_path": validation["manifest_path"], "output": str(args.output.resolve()), "canonical_config_sha256": validation["canonical_config_sha256"], "new_manifest_sha256": validation.get("new_manifest_sha256"), "issues": validation["issues"]}, ensure_ascii=False, indent=2))
    return 0 if status == ModuleStatus.SUCCESS else 1


def command_structure_crop_real_smoke(args: argparse.Namespace) -> int:
    report = run_structure_crop_real_smoke(
        crop=args.crop, context_crop=args.context_crop, figure_image=args.figure_image,
        compound_label=args.compound_label, reaction_role=args.reaction_role, config_path=args.config,
        output_dir=args.output_dir, fixture_manifest=args.fixture_manifest,
        molscribe_command=_parse_command_json(args.molscribe_command_json, "--molscribe-command-json"),
        molscribe_checkpoint=args.molscribe_checkpoint,
        rdkit_command=_parse_command_json(args.rdkit_command_json, "--rdkit-command-json"),
        rdkit_render_command=_parse_command_json(args.rdkit_render_command_json, "--rdkit-render-command-json"),
        stereo_audit_command=_parse_command_json(args.stereo_audit_command_json, "--stereo-audit-command-json"),
        visual_review_response=args.visual_review_response,
        decimer_command=_parse_command_json(args.decimer_command_json, "--decimer-command-json") if args.decimer_command_json else None,
        decimer_checkpoint=args.decimer_checkpoint,
        decimer_timeout_seconds=args.decimer_timeout_seconds,
        molscribe_startup_timeout_seconds=args.molscribe_worker_startup_timeout,
        source_pdf=args.source_pdf,
        source_page_number=args.source_page_number,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["status"] == "COMPONENT_STRUCTURE_SMOKE_PASS" else 1


def command_instance_structure_real_smoke(args: argparse.Namespace) -> int:
    report = run_instance_structure_real_smoke(
        selected_crops_path=args.selected_structure_crops,
        config_path=args.config,
        output_dir=args.output_dir,
        molscribe_command=_parse_command_json(args.molscribe_command_json, "--molscribe-command-json"),
        molscribe_checkpoint=args.molscribe_checkpoint,
        rdkit_command=_parse_command_json(args.rdkit_command_json, "--rdkit-command-json"),
        rdkit_render_command=_parse_command_json(args.rdkit_render_command_json, "--rdkit-render-command-json"),
        stereo_audit_command=_parse_command_json(args.stereo_audit_command_json, "--stereo-audit-command-json"),
        visual_review_response=args.visual_review_response,
        molscribe_startup_timeout_seconds=args.molscribe_worker_startup_timeout,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["status"] == "INSTANCE_STRUCTURE_SMOKE_PASS" else 1


def command_instance_structure_real_smoke_finalize(args: argparse.Namespace) -> int:
    report = finalize_instance_structure_real_smoke(
        selected_crops_path=args.selected_structure_crops,
        output_dir=args.output_dir,
        visual_review_response=args.visual_review_response,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["status"] == "INSTANCE_STRUCTURE_SMOKE_PASS" else 1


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
        # Windows PowerShell removes the embedded JSON quote characters when
        # a variable is forwarded to a native executable, yielding a value
        # such as ``[C:\\python.exe,D:\\worker.py]``.  Accept only that
        # narrow, comma-delimited form as a transport compatibility shim; it
        # remains an explicit token list and never invokes a shell.
        stripped = value.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            command = [item.strip().strip("\"'") for item in stripped[1:-1].split(",")]
        else:
            raise SystemExit(f"{flag} must be a JSON array of command tokens.") from exc
    if not isinstance(command, list) or not command or any(not isinstance(item, str) or not item for item in command):
        raise SystemExit(f"{flag} must be a non-empty JSON array of strings.")
    return tuple(command)


def _runtime_manifest_identity(path: Path | None, flag: str) -> tuple[Path, dict[str, Any]]:
    if path is None:
        raise SystemExit(f"{flag} is required when a real image backend is configured.")
    resolved = path.resolve()
    if not resolved.is_file():
        raise SystemExit(f"{flag} does not exist: {resolved}")
    return resolved, {"manifest_path": str(resolved), "manifest_sha256": sha256_file(resolved)}


def _require_sha256(value: str | None, flag: str) -> str | None:
    if value is None:
        return None
    normalized = value.strip().lower()
    try:
        valid_hex = len(normalized) == 64 and int(normalized, 16) >= 0
    except ValueError:
        valid_hex = False
    if not valid_hex:
        raise SystemExit(f"{flag} must be exactly 64 hexadecimal characters.")
    return normalized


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
    if sum(bool(value) for value in (args.openchemie_runner, args.openchemie_command, args.openchemie_worker_command_json)) > 1:
        raise SystemExit("Use only one of --openchemie-runner, --openchemie-command, or --openchemie-worker-command-json.")
    command = tuple(args.openchemie_command) or ((str(args.openchemie_runner.resolve()),) if args.openchemie_runner is not None else ())
    worker_command = _parse_command_json(args.openchemie_worker_command_json, "--openchemie-worker-command-json") if args.openchemie_worker_command_json else ()
    module = OpenChemIESemanticParser(
        TextSemanticSettings(
            document_layout_path=layout_path,
            lexicon_path=args.lexicon,
            openchemie_command=command,
            openchemie_worker_command=worker_command,
            openchemie_startup_timeout_seconds=args.openchemie_startup_timeout,
            openchemie_inference_timeout_seconds=args.openchemie_inference_timeout,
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


def command_paper_evidence_index(args: argparse.Namespace) -> int:
    for name, path in (("--document-layout", args.document_layout), ("--chemical-semantics", args.chemical_semantics), *(("--si-layout", path) for path in args.si_layout)):
        if not path.is_file():
            raise SystemExit(f"{name} does not exist: {path}")
    config = load_config(args.config.resolve())
    run_id = args.run_id or datetime.now(UTC).strftime("paper-evidence-index-%Y%m%dT%H%M%SZ")
    context = RunContext(run_id=run_id, run_dir=(args.output_root / run_id).resolve(), config=config)
    result = run_external_stage(
        context=context,
        module=PaperEvidenceIndexer(PaperEvidenceIndexerSettings(args.document_layout, args.chemical_semantics, tuple(args.si_layout))),
        explicit_inputs={"document_layout": args.document_layout, "chemical_semantics": args.chemical_semantics, "si_layout": tuple(args.si_layout)},
    )
    print(json.dumps({
        "run_id": run_id,
        "run_dir": str(context.run_dir),
        "status": result.status.value,
        "paper_evidence_index_artifact_path": str(context.artifact_dir / "paper_evidence_index" / "paper_evidence_index.json"),
        "paper_evidence_index_jsonl_path": result.artifact["data"]["outputs"]["paper_evidence_index_jsonl"],
        "issues": result.artifact["issues"],
    }, ensure_ascii=False, indent=2))
    return 1 if result.status in {ModuleStatus.FAILED, ModuleStatus.BLOCKED_DEPENDENCY} else 0


def command_candidate_evidence_bundles(args: argparse.Namespace) -> int:
    required = (("--paper-evidence-index", args.paper_evidence_index), ("--crop-qc", args.crop_qc), ("--ocsr-candidates", args.ocsr_candidates))
    optional = (("--validated-structures", args.validated_structures), ("--visual-structure-review", args.visual_structure_review), ("--stereo-evidence", args.stereo_evidence))
    for name, path in (*required, *optional):
        if path is not None and not path.is_file():
            raise SystemExit(f"{name} does not exist: {path}")
    config = load_config(args.config.resolve())
    run_id = args.run_id or datetime.now(UTC).strftime("candidate-evidence-%Y%m%dT%H%M%SZ")
    context = RunContext(run_id=run_id, run_dir=(args.output_root / run_id).resolve(), config=config)
    settings = CandidateEvidenceRetrieverSettings(
        paper_evidence_index_path=args.paper_evidence_index, crop_qc_path=args.crop_qc, ocsr_candidates_path=args.ocsr_candidates,
        validated_structures_path=args.validated_structures, visual_structure_review_path=args.visual_structure_review, stereo_evidence_path=args.stereo_evidence,
    )
    result = run_external_stage(
        context=context, module=CandidateEvidenceRetriever(settings),
        explicit_inputs={"paper_evidence_index": args.paper_evidence_index, "crop_qc": args.crop_qc, "ocsr_candidates": args.ocsr_candidates, "validated_structures": args.validated_structures or "", "visual_structure_review": args.visual_structure_review or "", "stereo_evidence": args.stereo_evidence or ""},
    )
    print(json.dumps({"run_id": run_id, "run_dir": str(context.run_dir), "status": result.status.value, "candidate_evidence_path": result.artifact["data"]["outputs"]["candidate_evidence_bundles_json"], "issues": result.artifact["issues"]}, ensure_ascii=False, indent=2))
    return 1 if result.status in {ModuleStatus.FAILED, ModuleStatus.BLOCKED_DEPENDENCY} else 0


def command_evidence_arbitrate(args: argparse.Namespace) -> int:
    if not args.candidate_evidence.is_file():
        raise SystemExit(f"--candidate-evidence does not exist: {args.candidate_evidence}")
    config = load_config(args.config.resolve())
    run_id = args.run_id or datetime.now(UTC).strftime("evidence-arbitration-%Y%m%dT%H%M%SZ")
    context = RunContext(run_id=run_id, run_dir=(args.output_root / run_id).resolve(), config=config)
    result = run_external_stage(
        context=context, module=EvidenceArbitrator(EvidenceArbitratorSettings(args.candidate_evidence)),
        explicit_inputs={"candidate_evidence": args.candidate_evidence},
    )
    print(json.dumps({"run_id": run_id, "run_dir": str(context.run_dir), "status": result.status.value, "outputs": result.artifact["data"]["outputs"], "status_summary": result.artifact["data"]["status_summary"], "issues": result.artifact["issues"]}, ensure_ascii=False, indent=2))
    return 1 if result.status in {ModuleStatus.FAILED, ModuleStatus.BLOCKED_DEPENDENCY} else 0


def command_reaction_topology(args: argparse.Namespace) -> int:
    layout_path = args.document_layout.resolve()
    if not layout_path.is_file():
        raise SystemExit(f"--document-layout does not exist: {layout_path}")
    semantics_path = args.chemical_semantics.resolve()
    if not semantics_path.is_file():
        raise SystemExit(f"--chemical-semantics does not exist: {semantics_path}")
    worker_command = _parse_command_json(args.openchemie_worker_command_json, "--openchemie-worker-command-json") if args.openchemie_worker_command_json else ()
    backend_configured = bool(args.openchemie_endpoint or args.openchemie_command or worker_command)
    if sum(bool(value) for value in (args.openchemie_endpoint, args.openchemie_command, worker_command)) > 1:
        raise SystemExit("Use only one OpenChemIE image backend: --openchemie-endpoint, --openchemie-command, or --openchemie-worker-command-json.")
    if args.openchemie_command and not args.allow_one_shot_openchemie_compatibility:
        raise SystemExit("--openchemie-command is compatibility-only; production model runs require --openchemie-worker-command-json. Pass --allow-one-shot-openchemie-compatibility only for an explicit legacy diagnostic.")
    worker_model_paths = tuple(path.resolve() for path in args.openchemie_worker_model_path)
    if worker_command and not worker_model_paths:
        raise SystemExit("--openchemie-worker-model-path is required with --openchemie-worker-command-json so model weights are fingerprinted.")
    for path in worker_model_paths:
        if not path.exists():
            raise SystemExit(f"--openchemie-worker-model-path does not exist: {path}")
    runtime_manifest_path: Path | None = None
    runtime_identity: dict[str, Any] | None = None
    if backend_configured:
        runtime_manifest_path, runtime_identity = _runtime_manifest_identity(
            args.openchemie_runtime_manifest,
            "--openchemie-runtime-manifest",
        )
    endpoint_manifest_path = args.openchemie_endpoint_manifest.resolve() if args.openchemie_endpoint_manifest is not None else None
    if endpoint_manifest_path is not None and not endpoint_manifest_path.is_file():
        raise SystemExit(f"--openchemie-endpoint-manifest does not exist: {endpoint_manifest_path}")
    endpoint_manifest_sha256 = _require_sha256(
        args.openchemie_endpoint_manifest_sha256,
        "--openchemie-endpoint-manifest-sha256",
    )
    if endpoint_manifest_path is not None and endpoint_manifest_sha256 is not None and sha256_file(endpoint_manifest_path) != endpoint_manifest_sha256:
        raise SystemExit("--openchemie-endpoint-manifest does not match --openchemie-endpoint-manifest-sha256.")
    endpoint_checkpoint_sha256 = _require_sha256(
        args.openchemie_endpoint_checkpoint_sha256,
        "--openchemie-endpoint-checkpoint-sha256",
    )
    if args.openchemie_endpoint and endpoint_manifest_path is None and endpoint_manifest_sha256 is None:
        raise SystemExit("--openchemie-endpoint requires --openchemie-endpoint-manifest or --openchemie-endpoint-manifest-sha256.")
    if not args.openchemie_endpoint and (endpoint_manifest_path is not None or endpoint_manifest_sha256 is not None or endpoint_checkpoint_sha256 is not None):
        raise SystemExit("OpenChemIE endpoint identity flags require --openchemie-endpoint.")
    if args.openchemie_worker_startup_timeout < 1 or args.openchemie_worker_inference_timeout < 1:
        raise SystemExit("OpenChemIE persistent-worker timeouts must be positive.")
    config = load_config(args.config.resolve())
    run_id = args.run_id or datetime.now(UTC).strftime("reaction-topology-%Y%m%dT%H%M%SZ")
    runtime_fingerprints = (
        {"openchemie": runtime_identity, "rxnscribe": runtime_identity}
        if runtime_identity is not None
        else {}
    )
    context = RunContext(
        run_id=run_id,
        run_dir=(args.output_root / run_id).resolve(),
        config=config,
        runtime_fingerprints=runtime_fingerprints,
    )
    module = OpenChemIEReactionTopologyParser(
        TopologySettings(
            document_layout_path=layout_path,
            chemical_semantics_path=semantics_path,
            openchemie_command=tuple(args.openchemie_command),
            openchemie_worker_command=worker_command,
            openchemie_worker_model_paths=worker_model_paths,
            openchemie_endpoint=args.openchemie_endpoint,
            openchemie_endpoint_manifest_path=endpoint_manifest_path,
            openchemie_endpoint_manifest_sha256=endpoint_manifest_sha256,
            openchemie_endpoint_checkpoint_sha256=endpoint_checkpoint_sha256,
            openchemie_runtime_manifest_path=runtime_manifest_path,
            allow_one_shot_compatibility=bool(args.allow_one_shot_openchemie_compatibility),
            openchemie_startup_timeout_seconds=args.openchemie_worker_startup_timeout,
            openchemie_inference_timeout_seconds=args.openchemie_worker_inference_timeout,
            render_visualization=not args.no_visualization,
            prefer_rendered_page_crops=args.prefer_rendered_page_crops,
        )
    )
    result = run_external_stage(
        context=context,
        module=module,
        explicit_inputs={
            "document_layout": layout_path,
            "chemical_semantics": semantics_path,
            "openchemie_endpoint": args.openchemie_endpoint or "",
            "openchemie_endpoint_manifest": endpoint_manifest_path or "",
            "openchemie_endpoint_manifest_sha256": endpoint_manifest_sha256 or "",
            "openchemie_endpoint_checkpoint_sha256": endpoint_checkpoint_sha256 or "",
            "openchemie_runtime_manifest": runtime_manifest_path or "",
            "openchemie_one_shot_command": tuple(args.openchemie_command),
            "allow_one_shot_openchemie_compatibility": bool(args.allow_one_shot_openchemie_compatibility),
            "openchemie_worker_command": worker_command,
            "openchemie_worker_model_paths": worker_model_paths,
            "openchemie_worker_startup_timeout_seconds": args.openchemie_worker_startup_timeout,
            "openchemie_worker_inference_timeout_seconds": args.openchemie_worker_inference_timeout,
        },
    )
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
    labels_path = args.figure_labels.resolve() if args.figure_labels is not None else None
    paths = [("--chemical-semantics", semantics_path), ("--reaction-topology", topology_path)]
    if labels_path is not None:
        paths.append(("--figure-labels", labels_path))
    for flag, path in paths:
        if not path.is_file():
            raise SystemExit(f"{flag} does not exist: {path}")
    config = load_config(args.config.resolve())
    run_id = args.run_id or datetime.now(UTC).strftime("multimodal-mapping-%Y%m%dT%H%M%SZ")
    context = RunContext(run_id=run_id, run_dir=(args.output_root / run_id).resolve(), config=config)
    module = ReactionMultimodalMapper(
        MultimodalMappingSettings(chemical_semantics_path=semantics_path, reaction_topology_path=topology_path, figure_labels_path=labels_path)
    )
    result = run_external_stage(context=context, module=module, explicit_inputs={"chemical_semantics": semantics_path, "reaction_topology": topology_path, "figure_labels": labels_path or ""})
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


def command_figure_labels(args: argparse.Namespace) -> int:
    paths = {"--document-layout": args.document_layout.resolve(), "--reaction-topology": args.reaction_topology.resolve()}
    if args.structure_segments is not None:
        paths["--structure-segments"] = args.structure_segments.resolve()
    for flag, path in paths.items():
        if not path.is_file():
            raise SystemExit(f"{flag} does not exist: {path}")
    if not 1 <= args.ocr_scale <= 8:
        raise SystemExit("--ocr-scale must be in the inclusive range 1..8.")
    config = load_config(args.config.resolve())
    run_id = args.run_id or datetime.now(UTC).strftime("figure-labels-%Y%m%dT%H%M%SZ")
    context = RunContext(run_id=run_id, run_dir=(args.output_root / run_id).resolve(), config=config)
    module = FigureLabelResolver(
        FigureLabelSettings(
            document_layout_path=paths["--document-layout"], reaction_topology_path=paths["--reaction-topology"],
            structure_segments_path=paths.get("--structure-segments"), ocr_command=_parse_command_json(args.ocr_command_json, "--ocr-command-json") if args.ocr_command_json else (),
            ocr_timeout_seconds=args.ocr_timeout, ocr_scale=args.ocr_scale, structure_redetect_endpoint=args.structure_redetect_endpoint,
            structure_detector_command=_parse_command_json(args.structure_detector_command_json, "--structure-detector-command-json") if args.structure_detector_command_json else (),
            figure_ids=_parse_identifiers(args.figures), segment_ids=_parse_identifiers(args.segments), render_visualization=not args.no_visualization,
        )
    )
    result = run_external_stage(context=context, module=module, explicit_inputs={"document_layout": paths["--document-layout"], "reaction_topology": paths["--reaction-topology"], "structure_segments": paths.get("--structure-segments") or "", "ocr_command": args.ocr_command_json or "", "structure_detector_command": args.structure_detector_command_json or "", "structure_redetect_endpoint": args.structure_redetect_endpoint or ""})
    print(json.dumps({"run_id": run_id, "run_dir": str(context.run_dir), "status": result.status.value, "figure_labels_path": str(context.artifact_dir / "figure_label_resolver" / "figure_labels.json"), "status_summary": result.artifact["data"]["status_summary"], "issues": result.artifact["issues"]}, ensure_ascii=False, indent=2))
    return 1 if result.status in {ModuleStatus.FAILED, ModuleStatus.BLOCKED_DEPENDENCY} else 0


def command_scope_redetect(args: argparse.Namespace) -> int:
    paths = {
        "--figure-labels": args.figure_labels.resolve(),
        "--structure-redetection-tasks": args.structure_redetection_tasks.resolve(),
        "--scope-cards": args.scope_cards.resolve(),
        "--scope-card-regions": args.scope_card_regions.resolve(),
    }
    for flag, path in paths.items():
        if not path.is_file():
            raise SystemExit(f"{flag} does not exist: {path}")
    if bool(args.structure_detector_command_json) == bool(args.structure_redetect_endpoint):
        raise SystemExit("Specify exactly one real detector backend: --structure-detector-command-json or --structure-redetect-endpoint.")
    if args.detector_timeout <= 0:
        raise SystemExit("--detector-timeout must be positive.")
    command = _parse_command_json(args.structure_detector_command_json, "--structure-detector-command-json") if args.structure_detector_command_json else ()
    detector = JsonlPersistentLocalStructureDetector(command, args.detector_timeout) if command else RemoteStructureDetector(args.structure_redetect_endpoint, args.detector_timeout)
    config = load_config(args.config.resolve())
    run_id = args.run_id or datetime.now(UTC).strftime("scope-redetect-%Y%m%dT%H%M%SZ")
    context = RunContext(run_id=run_id, run_dir=(args.output_root / run_id).resolve(), config=config)
    module = ScopeRedetectionRunner(
        ScopeRedetectionSettings(
            figure_labels_path=paths["--figure-labels"], tasks_path=paths["--structure-redetection-tasks"],
            scope_cards_path=paths["--scope-cards"], card_regions_path=paths["--scope-card-regions"],
            detector_timeout_seconds=args.detector_timeout,
        ),
        detector,
    )
    try:
        result = run_external_stage(
            context=context, module=module,
            explicit_inputs={**paths, "structure_detector_command": args.structure_detector_command_json or "", "structure_redetect_endpoint": args.structure_redetect_endpoint or "", "detector_timeout_seconds": args.detector_timeout},
        )
    finally:
        detector.close()
    stage_dir = context.artifact_dir / "scope_structure_redetection"
    print(json.dumps({"run_id": run_id, "run_dir": str(context.run_dir), "status": result.status.value, "scope_resolution_report_path": str(stage_dir / "scope_resolution_report.json"), "structure_redetection_results_path": str(stage_dir / "structure_redetection_results.json"), "scope_cards_path": str(stage_dir / "scope_cards.json"), "metrics": result.artifact.get("metrics", {}), "issues": result.artifact["issues"]}, ensure_ascii=False, indent=2))
    return 1 if result.status in {ModuleStatus.FAILED, ModuleStatus.BLOCKED_DEPENDENCY} else 0


def command_scope_crop_refine(args: argparse.Namespace) -> int:
    if args.adaptive_max_iterations < 1:
        raise SystemExit("--adaptive-max-iterations must be at least 1")
    if args.high_resolution_render_dpi < 72:
        raise SystemExit("--high-resolution-render-dpi must be at least 72")
    if args.high_resolution_pdf is not None and (args.pdf_page_number is None or args.pdf_page_number < 1):
        raise SystemExit("--pdf-page-number must be a positive one-based page number when --high-resolution-pdf is supplied")
    if args.diagnostic_ocsr:
        missing = []
        if not args.diagnostic_molscribe_worker_command_json:
            missing.append("--diagnostic-molscribe-worker-command-json")
        if args.diagnostic_molscribe_checkpoint is None:
            missing.append("--diagnostic-molscribe-checkpoint")
        if not args.diagnostic_rdkit_command_json:
            missing.append("--diagnostic-rdkit-command-json")
        if not args.diagnostic_rdkit_render_command_json:
            missing.append("--diagnostic-rdkit-render-command-json")
        if not args.diagnostic_stereo_audit_command_json:
            missing.append("--diagnostic-stereo-audit-command-json")
        if missing:
            raise SystemExit(f"--diagnostic-ocsr requires: {', '.join(missing)}")
    paths = {
        "--structure-redetection-results": args.structure_redetection_results.resolve(),
        "--figure-labels": args.figure_labels.resolve(),
        "--scope-cards": args.scope_cards.resolve(),
    }
    for flag, path in paths.items():
        if not path.is_file():
            raise SystemExit(f"{flag} does not exist: {path}")
    for flag, path in (("--parent-page-raster", args.parent_page_raster), ("--high-resolution-pdf", args.high_resolution_pdf), ("--diagnostic-molscribe-checkpoint", args.diagnostic_molscribe_checkpoint), ("--diagnostic-visual-review-response", args.diagnostic_visual_review_response)):
        if path is not None and not path.is_file():
            raise SystemExit(f"{flag} does not exist: {path}")
    config = load_config(args.config.resolve())
    run_id = args.run_id or datetime.now(UTC).strftime("scope-crop-refine-%Y%m%dT%H%M%SZ")
    context = RunContext(run_id=run_id, run_dir=(args.output_root / run_id).resolve(), config=config)
    module = StructureCropRefiner(
        StructureCropRefinerSettings(
            redetection_results_path=paths["--structure-redetection-results"],
            figure_labels_path=paths["--figure-labels"], scope_cards_path=paths["--scope-cards"],
            model_input_mode=args.model_input_mode,
            masked_input_enabled=args.masked_input_enabled,
            adaptive_max_iterations=args.adaptive_max_iterations,
            parent_page_raster=args.parent_page_raster.resolve() if args.parent_page_raster else None,
            high_resolution_pdf=args.high_resolution_pdf.resolve() if args.high_resolution_pdf else None,
            pdf_page_number=args.pdf_page_number,
            high_resolution_render_dpi=args.high_resolution_render_dpi,
            diagnostic_ocsr_enabled=args.diagnostic_ocsr,
            diagnostic_molscribe_command=_parse_command_json(args.diagnostic_molscribe_worker_command_json, "--diagnostic-molscribe-worker-command-json") if args.diagnostic_molscribe_worker_command_json else (),
            diagnostic_molscribe_checkpoint=args.diagnostic_molscribe_checkpoint.resolve() if args.diagnostic_molscribe_checkpoint else None,
            diagnostic_rdkit_command=_parse_command_json(args.diagnostic_rdkit_command_json, "--diagnostic-rdkit-command-json") if args.diagnostic_rdkit_command_json else (),
            diagnostic_rdkit_render_command=_parse_command_json(args.diagnostic_rdkit_render_command_json, "--diagnostic-rdkit-render-command-json") if args.diagnostic_rdkit_render_command_json else (),
            diagnostic_stereo_audit_command=_parse_command_json(args.diagnostic_stereo_audit_command_json, "--diagnostic-stereo-audit-command-json") if args.diagnostic_stereo_audit_command_json else (),
            diagnostic_visual_review_response=args.diagnostic_visual_review_response.resolve() if args.diagnostic_visual_review_response else None,
        )
    )
    result = run_external_stage(context=context, module=module, explicit_inputs=paths)
    stage_dir = context.artifact_dir / "scope_structure_crop_refinement"
    print(json.dumps({"run_id": run_id, "run_dir": str(context.run_dir), "status": result.status.value, "selected_structure_crops_path": str(stage_dir / "selected_structure_crops.json"), "structure_crop_qc_path": str(stage_dir / "structure_crop_qc.json"), "mask_aware_crop_qc_path": str(stage_dir / "mask_aware_crop_qc.json"), "structure_roi_masks_path": str(stage_dir / "structure_roi_masks.json"), "target_shape_extraction_path": str(stage_dir / "target_shape_extraction.json"), "target_mask_recovery_path": str(stage_dir / "target_mask_recovery.json"), "source_extent_resolution_path": str(stage_dir / "source_extent_resolution.json"), "parent_source_recrops_path": str(stage_dir / "parent_source_recrops.json"), "source_coordinate_transforms_path": str(stage_dir / "source_coordinate_transforms.json"), "boundary_diagnostics_path": str(stage_dir / "boundary_diagnostics.json"), "diagnostic_ocsr_results_path": str(stage_dir / "diagnostic_ocsr_results.json"), "crop_mask_projections_path": str(stage_dir / "crop_mask_projections.json"), "pixelwise_mask_metrics_path": str(stage_dir / "pixelwise_mask_metrics.json"), "adaptive_crop_iterations_path": str(stage_dir / "adaptive_crop_iterations.json"), "adaptive_crop_actions_path": str(stage_dir / "adaptive_crop_actions.json"), "final_safe_crop_path": str(stage_dir / "final_safe_crop.json"), "safe_expansion_plans_path": str(stage_dir / "safe_expansion_plans.json"), "review_queue_path": str(stage_dir / "structure_crop_review_queue.json"), "metrics": result.artifact.get("metrics", {}), "issues": result.artifact["issues"]}, ensure_ascii=False, indent=2))
    return 1 if result.status in {ModuleStatus.FAILED, ModuleStatus.BLOCKED_DEPENDENCY} else 0


def command_series_reactions(args: argparse.Namespace) -> int:
    paths = {"--document-layout": args.document_layout.resolve(), "--chemical-semantics": args.chemical_semantics.resolve(), "--reaction-topology": args.reaction_topology.resolve(), "--figure-labels": args.figure_labels.resolve(), "--scope-semantics": args.scope_semantics.resolve()}
    if args.validated_structures is not None:
        paths["--validated-structures"] = args.validated_structures.resolve()
    for flag, path in paths.items():
        if not path.is_file():
            raise SystemExit(f"{flag} does not exist: {path}")
    config = load_config(args.config.resolve())
    run_id = args.run_id or datetime.now(UTC).strftime("series-reactions-%Y%m%dT%H%M%SZ")
    context = RunContext(run_id=run_id, run_dir=(args.output_root / run_id).resolve(), config=config)
    module = SeriesReactionResolver(
        SeriesReactionSettings(
            document_layout_path=paths["--document-layout"], chemical_semantics_path=paths["--chemical-semantics"], reaction_topology_path=paths["--reaction-topology"], figure_labels_path=paths["--figure-labels"],
            scope_semantics_path=paths["--scope-semantics"], validated_structures_path=paths.get("--validated-structures"), rdkit_command=_parse_command_json(args.rdkit_command_json, "--rdkit-command-json") if args.rdkit_command_json else (), rdkit_timeout_seconds=args.rdkit_timeout, figure_ids=_parse_identifiers(args.figures),
        )
    )
    result = run_external_stage(context=context, module=module, explicit_inputs={"document_layout": paths["--document-layout"], "chemical_semantics": paths["--chemical-semantics"], "reaction_topology": paths["--reaction-topology"], "figure_labels": paths["--figure-labels"], "scope_semantics": paths["--scope-semantics"], "validated_structures": paths.get("--validated-structures") or "", "rdkit_command": args.rdkit_command_json or ""})
    print(json.dumps({"run_id": run_id, "run_dir": str(context.run_dir), "status": result.status.value, "series_reactions_path": str(context.artifact_dir / "series_reaction_resolver" / "series_reactions.json"), "status_summary": result.artifact["data"]["status_summary"], "issues": result.artifact["issues"]}, ensure_ascii=False, indent=2))
    return 1 if result.status in {ModuleStatus.FAILED, ModuleStatus.BLOCKED_DEPENDENCY} else 0


def command_scope_semantics(args: argparse.Namespace) -> int:
    paths = {
        "--document-layout": args.document_layout.resolve(),
        "--chemical-semantics": args.chemical_semantics.resolve(),
        "--reaction-topology": args.reaction_topology.resolve(),
        "--figure-labels": args.figure_labels.resolve(),
    }
    if args.structure_label_mapping is not None:
        paths["--structure-label-mapping"] = args.structure_label_mapping.resolve()
    for flag, path in paths.items():
        if not path.is_file():
            raise SystemExit(f"{flag} does not exist: {path}")
    config = load_config(args.config.resolve())
    run_id = args.run_id or datetime.now(UTC).strftime("scope-semantics-%Y%m%dT%H%M%SZ")
    context = RunContext(run_id=run_id, run_dir=(args.output_root / run_id).resolve(), config=config)
    module = ScopeSemanticResolver(
        ScopeSemanticSettings(
            document_layout_path=paths["--document-layout"],
            chemical_semantics_path=paths["--chemical-semantics"],
            reaction_topology_path=paths["--reaction-topology"],
            figure_labels_path=paths["--figure-labels"],
            figure_ids=_parse_identifiers(args.figures),
            structure_label_mapping_path=paths.get("--structure-label-mapping"),
        )
    )
    result = run_external_stage(context=context, module=module, explicit_inputs={"document_layout": paths["--document-layout"], "chemical_semantics": paths["--chemical-semantics"], "reaction_topology": paths["--reaction-topology"], "figure_labels": paths["--figure-labels"], "structure_label_mapping": paths.get("--structure-label-mapping") or ""})
    print(json.dumps({"run_id": run_id, "run_dir": str(context.run_dir), "status": result.status.value, "scope_semantics_path": str(context.artifact_dir / "scope_semantic_resolver" / "scope_semantics.json"), "status_summary": result.artifact["data"]["status_summary"], "issues": result.artifact["issues"]}, ensure_ascii=False, indent=2))
    return 1 if result.status in {ModuleStatus.FAILED, ModuleStatus.BLOCKED_DEPENDENCY} else 0


def command_topology_resume(args: argparse.Namespace) -> int:
    paths = {
        "--document-layout": args.document_layout.resolve(),
        "--chemical-semantics": args.chemical_semantics.resolve(),
        "--reaction-topology": args.reaction_topology.resolve(),
        "--figure-labels": args.figure_labels.resolve(),
        "--figure-label-resolution-report": args.figure_label_resolution_report.resolve(),
        "--scope-cards": args.scope_cards.resolve(),
        "--structure-label-mapping": args.structure_label_mapping.resolve(),
        "--scope-semantics": args.scope_semantics.resolve(),
    }
    if args.review_decisions is not None:
        paths["--review-decisions"] = args.review_decisions.resolve()
    for flag, path in paths.items():
        if not path.is_file():
            raise SystemExit(f"{flag} does not exist: {path}")
    config = load_config(args.config.resolve())
    run_id = args.run_id or datetime.now(UTC).strftime("topology-resume-%Y%m%dT%H%M%SZ")
    context = RunContext(run_id=run_id, run_dir=(args.output_root / run_id).resolve(), config=config)
    result = run_external_stage(
        context=context,
        module=TopologyResumeResolver(
            TopologyResumeSettings(
                document_layout_path=paths["--document-layout"],
                chemical_semantics_path=paths["--chemical-semantics"],
                reaction_topology_path=paths["--reaction-topology"],
                figure_labels_path=paths["--figure-labels"],
                figure_label_resolution_report_path=paths["--figure-label-resolution-report"],
                scope_cards_path=paths["--scope-cards"],
                structure_label_mapping_path=paths["--structure-label-mapping"],
                scope_semantics_path=paths["--scope-semantics"],
                review_decisions_path=paths.get("--review-decisions"),
            )
        ),
        explicit_inputs={key.lstrip("-").replace("-", "_"): value for key, value in paths.items()},
    )
    payload = result.artifact["data"]
    print(json.dumps({"run_id": run_id, "run_dir": str(context.run_dir), "status": result.status.value, **payload, "issues": result.artifact["issues"]}, ensure_ascii=False, indent=2))
    return 1 if result.status in {ModuleStatus.FAILED, ModuleStatus.BLOCKED_DEPENDENCY} else 0


def command_formal_recovery_resume(args: argparse.Namespace) -> int:
    """Create new, validated envelopes around existing public projections.

    This deliberately has no model or document-parser dependency.  A topology
    that remains under review is written as a non-releasing formal candidate,
    never promoted to a release-capable checkpoint.
    """
    paths = {
        "chemical_semantics": args.chemical_semantics.resolve(),
        "figure_labels": args.figure_labels.resolve(),
        "topology_resume": args.topology_resume.resolve(),
        "topology_fusion_report": args.topology_fusion_report.resolve(),
    }
    if args.multimodal_mapping is not None:
        paths["multimodal_mapping"] = args.multimodal_mapping.resolve()
    for name, value in (("scope_cards", args.scope_cards), ("structure_label_mapping", args.structure_label_mapping), ("confirmed_structure_pool", args.confirmed_structure_pool)):
        if value is not None:
            paths[name] = value.resolve()
    for name, path in paths.items():
        if not path.is_file():
            raise SystemExit(f"{name} does not exist: {path}")
    output = args.output_dir.resolve()
    output.mkdir(parents=True, exist_ok=True)
    adapter = ArtifactEnvelopeAdapter()
    adapters = (
        ("chemical_semantics", paths["chemical_semantics"], "chem_workflow.chemical_semantics", "semantic_parser", "parser_version", "normalized_chemical_semantics.json"),
        ("figure_labels", paths["figure_labels"], "chem_workflow.figure_labels", "figure_label_resolver", "resolver_version", "normalized_figure_labels.json"),
    )
    audit_rows: list[dict[str, object]] = []
    normalized: dict[str, str] = {}
    for logical_name, source, schema, producer, version_field, filename in adapters:
        adapted = adapter.adapt(source_path=source, schema_name=schema, producer_module=producer, version_field=version_field, run_id=args.run_id, stage_id=producer)
        destination = output / filename
        atomic_write_json(destination, adapted.artifact)
        normalized[logical_name] = str(destination)
        audit_rows.append(adapted.audit)
    formal_topology_path = output / "formal_reaction_topology.json"
    topology_artifact, promotion_report = TopologyPromotionValidator().promote(
        resume_path=paths["topology_resume"], fusion_report_path=paths["topology_fusion_report"], run_id=args.run_id, output_path=formal_topology_path,
    )
    atomic_write_json(formal_topology_path, topology_artifact)
    normalized["reaction_topology"] = str(formal_topology_path)
    audit_rows.append({"schema_name": "chem_workflow.reaction_topology", "original_source_path": str(paths["topology_resume"]), "original_sha256": sha256_file(paths["topology_resume"]), "source_producer": "topology_resume", "producer_version": TopologyPromotionValidator.version, "document_id": promotion_report["document_id"], "status": topology_artifact["status"], "valid": True, "promotion_status": promotion_report["promotion_status"]})
    if "multimodal_mapping" in paths:
        adapted = adapter.adapt(source_path=paths["multimodal_mapping"], schema_name="chem_workflow.multimodal_mapping", producer_module="multimodal_mapper", version_field="mapper_version", run_id=args.run_id, stage_id="multimodal_mapper")
        destination = output / "formal_multimodal_mapping.json"
        atomic_write_json(destination, adapted.artifact)
        normalized["multimodal_mapping"] = str(destination)
        audit_rows.append(adapted.audit)
        topology_objects = {str(item.get("structure_object_id")): item for item in topology_artifact["data"].get("structure_objects", []) if isinstance(item, dict)}
        source_labels = load_json(paths["figure_labels"]); source_labels = source_labels.get("data", source_labels) if isinstance(source_labels, dict) else {}
        label_bindings = {str(item.get("figure_object_id")): item for item in source_labels.get("bindings", []) if isinstance(item, dict) and item.get("mapping_status") == "MAPPING_CONFIRMED"}
        scope_cards = load_json(paths["scope_cards"]) if "scope_cards" in paths else {}; scope_cards = scope_cards.get("data", scope_cards) if isinstance(scope_cards, dict) else {}
        card_by_label = {str(item.get("compound_label")): item for item in scope_cards.get("cards", []) if isinstance(item, dict) and isinstance(item.get("compound_label"), str)}
        pool = load_json(paths["confirmed_structure_pool"]) if "confirmed_structure_pool" in paths else {}; pool = pool.get("data", pool) if isinstance(pool, dict) else {}
        fingerprint_by_structure = {str(item.get("structure_object_id")): item.get("confirmation_fingerprint") for item in pool.get("structures", []) if isinstance(item, dict)}
        resolutions: list[dict[str, object]] = []
        for mapping in adapted.artifact["data"].get("mappings", []):
            if not isinstance(mapping, dict):
                continue
            object_id = str(mapping.get("figure_object_id"))
            label_binding = label_bindings.get(object_id)
            label = mapping.get("compound_label") if isinstance(mapping.get("compound_label"), str) else None
            card = card_by_label.get(label) if label else None
            structure = topology_objects.get(object_id, {})
            confirmed = bool(label_binding and label and card and mapping.get("status") == "MULTIMODAL_CONFIRMED")
            resolutions.append({"structure_object_id": object_id, "scope_card_id": card.get("scope_card_id") if isinstance(card, dict) else None,
                "result_line_id": card.get("result_line_id") if isinstance(card, dict) else None, "label_token": label_binding.get("label_id") if isinstance(label_binding, dict) else None,
                "compound_label": label, "selected_crop_sha256": None, "confirmed_structure_fingerprint": fingerprint_by_structure.get(object_id),
                "figure_id": structure.get("figure_id"), "page_number": structure.get("page_number"), "bbox": structure.get("page_bbox"), "context_crop": None,
                "binding_status": "LABEL_BINDING_CONFIRMED" if confirmed else "LABEL_UNRESOLVED" if mapping.get("status") == "LABEL_UNRESOLVED" else "LABEL_BINDING_CONFLICT",
                "blocking_reason": None if confirmed else "MISSING_UNIQUE_LABEL_SCOPE_CARD_AND_STRUCTURE_EVIDENCE", "evidence_refs": list(mapping.get("mapping_evidence", [])),
                "release_to_graph": False, "release_to_csv": False})
        atomic_write_json(output / "formal_label_binding_resolution.json", {"run_id": args.run_id, "document_id": adapted.artifact["data"].get("document_id"), "resolutions": resolutions, "release_to_graph": False, "release_to_csv": False})
    audit = {"run_id": args.run_id, "adapter_version": ArtifactEnvelopeAdapter.version, "records": audit_rows, "false_release_count": 0}
    atomic_write_json(output / "artifact_envelope_audit.json", audit)
    atomic_write_json(output / "normalized_input_artifacts.json", {"run_id": args.run_id, "artifacts": normalized, "release_to_graph": False, "release_to_csv": False})
    atomic_write_json(output / "topology_promotion_report.json", promotion_report)
    print(json.dumps({"status": "SUCCESS" if promotion_report["promotion_status"] == "PROMOTED" else "REVIEW_REQUIRED", "output_dir": str(output), "normalized_input_artifacts": normalized, "topology_promotion_status": promotion_report["promotion_status"], "false_release_count": 0}, ensure_ascii=False, indent=2))
    return 0


def command_review_resume_status(args: argparse.Namespace) -> int:
    channels: list[ReviewChannel] = []
    if args.visual_package_root is not None:
        channels.append(
            ReviewChannel(
                name="visual_structure_review",
                package_root=args.visual_package_root,
                registry_path=args.visual_import_registry,
                request_filename="visual_review_request.json",
            )
        )
    elif args.visual_import_registry is not None:
        raise SystemExit("--visual-import-registry requires --visual-package-root")
    if args.ai_package_root is not None:
        channels.append(
            ReviewChannel(
                name="ai_vision_proposal",
                package_root=args.ai_package_root,
                registry_path=args.ai_import_registry,
                request_filename="ai_vision_proposal_request.json",
            )
        )
    elif args.ai_import_registry is not None:
        raise SystemExit("--ai-import-registry requires --ai-package-root")
    if not channels:
        raise SystemExit("Provide at least one package root: --visual-package-root or --ai-package-root")
    try:
        report = ReviewResumeStatus().build(channels=tuple(channels), output_path=args.output)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    print(json.dumps({"status": report["status"], "output": str(args.output.resolve()), "counts": report["counts"], "release_to_graph": False, "release_to_csv": False}, ensure_ascii=False, indent=2))
    return 0 if report["status"] != "REVIEW_IMPORT_CONFLICT" else 1


def command_partial_results_resume(args: argparse.Namespace) -> int:
    paths = {
        "--scope-cards": args.scope_cards.resolve(),
        "--structure-label-mapping": args.structure_label_mapping.resolve(),
        "--result-line-tokens": args.result_line_tokens.resolve(),
        "--topology-resume-report": args.topology_resume_report.resolve(),
        "--topology-unresolved-objects": args.topology_unresolved_objects.resolve(),
    }
    if args.confirmed_structure_pool is not None:
        paths["--confirmed-structure-pool"] = args.confirmed_structure_pool.resolve()
    if args.scope_card_result_bindings_v2 is not None:
        paths["--scope-card-result-bindings-v2"] = args.scope_card_result_bindings_v2.resolve()
    for flag, path in paths.items():
        if not path.is_file():
            raise SystemExit(f"{flag} does not exist: {path}")
    config = load_config(args.config.resolve())
    run_id = args.run_id or datetime.now(UTC).strftime("partial-results-resume-%Y%m%dT%H%M%SZ")
    context = RunContext(run_id=run_id, run_dir=(args.output_root / run_id).resolve(), config=config)
    result = run_external_stage(
        context=context,
        module=PartialResultsResumeResolver(
            PartialResultsResumeSettings(
                scope_cards_path=paths["--scope-cards"],
                structure_label_mapping_path=paths["--structure-label-mapping"],
                result_line_tokens_path=paths["--result-line-tokens"],
                topology_resume_report_path=paths["--topology-resume-report"],
                topology_unresolved_objects_path=paths["--topology-unresolved-objects"],
                confirmed_structure_pool_path=paths.get("--confirmed-structure-pool"),
                scope_card_result_bindings_v2_path=paths.get("--scope-card-result-bindings-v2"),
            )
        ),
        explicit_inputs={key.lstrip("-").replace("-", "_"): value for key, value in paths.items()},
    )
    payload = result.artifact["data"]
    print(json.dumps({"run_id": run_id, "run_dir": str(context.run_dir), "status": result.status.value, **payload, "issues": result.artifact["issues"]}, ensure_ascii=False, indent=2))
    return 1 if result.status in {ModuleStatus.FAILED, ModuleStatus.BLOCKED_DEPENDENCY} else 0

def command_scope_expand(args: argparse.Namespace) -> int:
    path=args.scope_semantics.resolve()
    if not path.is_file(): raise SystemExit("--scope-semantics does not exist")
    run_id=args.run_id or datetime.now(UTC).strftime("scope-expand-%Y%m%dT%H%M%SZ")
    context=RunContext(run_id=run_id,run_dir=(args.output_root/run_id).resolve(),config=load_config(args.config.resolve()))
    result=run_external_stage(context=context,module=ScopeSeriesExpander(ScopeSeriesExpanderSettings(path)),explicit_inputs={"scope_semantics":path})
    print(json.dumps({"status":result.status.value,"pair_tasks_path":str(context.artifact_dir/"scope_series_expander"/"pair_tasks.json")},ensure_ascii=False));return 1 if result.status in {ModuleStatus.FAILED,ModuleStatus.BLOCKED_DEPENDENCY} else 0

def command_build_reaction_instances(args: argparse.Namespace) -> int:
    paths={"pair_tasks":args.pair_tasks.resolve()}
    if args.validated_structures is not None: paths["validated_structures"]=args.validated_structures.resolve()
    if args.series_reactions is not None: paths["series_reactions"]=args.series_reactions.resolve()
    if any(not x.is_file() for x in paths.values()): raise SystemExit("provided input artifacts must exist")
    run_id=args.run_id or datetime.now(UTC).strftime("reaction-instances-%Y%m%dT%H%M%SZ");context=RunContext(run_id=run_id,run_dir=(args.output_root/run_id).resolve(),config=load_config(args.config.resolve()))
    command=_parse_command_json(args.rdkit_command_json,"--rdkit-command-json") if args.rdkit_command_json else ()
    result=run_external_stage(context=context,module=ScopeReactionInstanceBuilder(ScopeReactionInstanceSettings(paths["pair_tasks"],paths.get("validated_structures"),paths.get("series_reactions"),command,args.rdkit_timeout)),explicit_inputs={**paths,"rdkit_command":args.rdkit_command_json or ""})
    print(json.dumps({"status":result.status.value,"reaction_instances_path":str(context.artifact_dir/"scope_reaction_instance_builder"/"reaction_instances.json")},ensure_ascii=False));return 1 if result.status in {ModuleStatus.FAILED,ModuleStatus.BLOCKED_DEPENDENCY} else 0

def command_export_scope_csv(args: argparse.Namespace) -> int:
    path=args.reaction_instances.resolve()
    if not path.is_file():raise SystemExit("--reaction-instances does not exist")
    run_id=args.run_id or datetime.now(UTC).strftime("scope-csv-%Y%m%dT%H%M%SZ");context=RunContext(run_id=run_id,run_dir=(args.output_root/run_id).resolve(),config=load_config(args.config.resolve()))
    result=run_external_stage(context=context,module=ScopeCsvExporter(ScopeCsvExportSettings(path)),explicit_inputs={"reaction_instances":path})
    print(json.dumps(result.artifact["data"],ensure_ascii=False));return 1 if result.status in {ModuleStatus.FAILED,ModuleStatus.BLOCKED_DEPENDENCY} else 0

def _scope_v2_context(args: argparse.Namespace, prefix: str) -> RunContext:
    run_id = args.run_id or datetime.now(UTC).strftime(f"{prefix}-%Y%m%dT%H%M%SZ")
    return RunContext(run_id=run_id, run_dir=(args.output_root / run_id).resolve(), config=load_config(args.config.resolve()))

def command_scope_semantic_attestation_v2(args: argparse.Namespace) -> int:
    paths = {
        "reaction_topology": args.reaction_topology.resolve(),
        "chemical_semantics": args.chemical_semantics.resolve(),
        "template_role_resolution": args.template_role_resolution.resolve(),
        "scope_cards": args.scope_cards.resolve(),
        "review_choices": args.review_choices.resolve(),
    }
    if any(not path.is_file() for path in paths.values()): raise SystemExit("provided input artifacts and review choices must exist")
    context = _scope_v2_context(args, "scope-semantic-attestation-v2")
    result = run_external_stage(
        context=context,
        module=ScopeSemanticAttestationV2(ScopeSemanticAttestationV2Settings(
            reaction_topology_path=paths["reaction_topology"], chemical_semantics_path=paths["chemical_semantics"],
            template_role_resolution_path=paths["template_role_resolution"], scope_cards_path=paths["scope_cards"],
            review_choices_path=paths["review_choices"],
        )),
        explicit_inputs=paths,
    )
    print(json.dumps({"status": result.status.value, "curated_scope_semantic_evidence_v2_path": str(context.artifact_dir / "scope_semantic_attestation_v2" / "curated_scope_semantic_evidence_v2.json"), "issues": result.artifact["issues"]}, ensure_ascii=False))
    return 1 if result.status in {ModuleStatus.FAILED, ModuleStatus.BLOCKED_DEPENDENCY} else 0

def command_scope_semantics_v2(args: argparse.Namespace) -> int:
    paths = {
        "reaction_topology": args.reaction_topology.resolve(),
        "chemical_semantics": args.chemical_semantics.resolve(),
        "template_role_resolution": args.template_role_resolution.resolve(),
        "physical_arrow_resolution": args.physical_arrow_resolution.resolve(),
        "scope_cards": args.scope_cards.resolve(),
    }
    if args.curated_scope_semantic_evidence_v2 is not None:
        paths["curated_scope_semantic_evidence_v2"] = args.curated_scope_semantic_evidence_v2.resolve()
    if args.scope_card_result_bindings_v2 is not None:
        paths["scope_card_result_bindings_v2"] = args.scope_card_result_bindings_v2.resolve()
    if any(not path.is_file() for path in paths.values()): raise SystemExit("provided input artifacts must exist")
    context = _scope_v2_context(args, "scope-semantics-v2")
    result = run_external_stage(
        context=context,
        module=ScopeSemanticResolverV2(ScopeSemanticV2Settings(
            reaction_topology_path=paths["reaction_topology"],
            chemical_semantics_path=paths["chemical_semantics"],
            template_role_resolution_path=paths["template_role_resolution"],
            physical_arrow_resolution_path=paths["physical_arrow_resolution"],
            scope_cards_path=paths["scope_cards"],
            curated_scope_semantic_evidence_v2_path=paths.get("curated_scope_semantic_evidence_v2"),
            scope_card_result_bindings_v2_path=paths.get("scope_card_result_bindings_v2"),
        )),
        explicit_inputs=paths,
    )
    print(json.dumps({"status": result.status.value, "scope_semantics_v2_path": str(context.artifact_dir / "scope_semantic_resolver_v2" / "scope_semantics_v2.json"), "issues": result.artifact["issues"]}, ensure_ascii=False))
    return 1 if result.status in {ModuleStatus.FAILED, ModuleStatus.BLOCKED_DEPENDENCY} else 0

def command_scope_card_result_bindings_v2(args: argparse.Namespace) -> int:
    paths = {"scope_cards": args.scope_cards.resolve()}
    if args.structure_segments is not None:
        paths["structure_segments"] = args.structure_segments.resolve()
    if not paths["scope_cards"].is_file():
        raise SystemExit("provided ScopeCard artifact must exist")
    if "structure_segments" in paths and not paths["structure_segments"].is_file():
        raise SystemExit("provided structure_segments artifact must exist")
    context = _scope_v2_context(args, "scope-card-result-bindings-v2")
    result = run_external_stage(
        context=context,
        module=ScopeCardResultBindingResolverV2(ScopeCardResultBindingV2Settings(paths["scope_cards"], paths.get("structure_segments"))),
        explicit_inputs=paths,
    )
    print(json.dumps({"status": result.status.value, "scope_card_result_bindings_v2_path": str(context.artifact_dir / "scope_card_result_binding_resolver_v2" / "scope_card_result_bindings_v2.json"), "issues": result.artifact["issues"]}, ensure_ascii=False))
    return 1 if result.status in {ModuleStatus.FAILED, ModuleStatus.BLOCKED_DEPENDENCY} else 0

def command_multimodal_binding_v2(args: argparse.Namespace) -> int:
    paths = {"scope_semantics_v2": args.scope_semantics_v2.resolve(), "scope_cards": args.scope_cards.resolve(), "structure_confirmation_fingerprints": args.structure_confirmation_fingerprints.resolve(), "confirmed_structure_pool": args.confirmed_structure_pool.resolve()}
    if any(not path.is_file() for path in paths.values()): raise SystemExit("provided input artifacts must exist")
    context = _scope_v2_context(args, "multimodal-binding-v2")
    result = run_external_stage(context=context, module=MultimodalBindingResolverV2(MultimodalBindingResolverV2Settings(paths["scope_semantics_v2"], paths["scope_cards"], paths["structure_confirmation_fingerprints"], paths["confirmed_structure_pool"])), explicit_inputs=paths)
    print(json.dumps({"status": result.status.value, "multimodal_binding_resolution_v2_path": str(context.artifact_dir / "multimodal_binding_resolver_v2" / "multimodal_binding_resolution_v2.json"), "issues": result.artifact["issues"]}, ensure_ascii=False))
    return 1 if result.status in {ModuleStatus.FAILED, ModuleStatus.BLOCKED_DEPENDENCY} else 0

def command_scope_expand_v2(args: argparse.Namespace) -> int:
    paths = {"scope_semantics_v2": args.scope_semantics_v2.resolve(), "multimodal_binding_resolution_v2": args.multimodal_binding_resolution_v2.resolve()}
    if any(not path.is_file() for path in paths.values()): raise SystemExit("provided input artifacts must exist")
    context = _scope_v2_context(args, "scope-expand-v2")
    result = run_external_stage(context=context, module=ScopeSeriesExpanderV2(ScopeSeriesExpanderV2Settings(paths["scope_semantics_v2"], paths["multimodal_binding_resolution_v2"])), explicit_inputs=paths)
    print(json.dumps({"status": result.status.value, "scope_pair_tasks_v2_path": str(context.artifact_dir / "scope_series_expander_v2" / "scope_pair_tasks_v2.json"), "issues": result.artifact["issues"]}, ensure_ascii=False))
    return 1 if result.status in {ModuleStatus.FAILED, ModuleStatus.BLOCKED_DEPENDENCY} else 0

def command_build_reaction_instances_v2(args: argparse.Namespace) -> int:
    paths = {"pair_tasks_v2": args.pair_tasks_v2.resolve(), "confirmed_structure_pool": args.confirmed_structure_pool.resolve()}
    if any(not path.is_file() for path in paths.values()): raise SystemExit("provided input artifacts must exist")
    context = _scope_v2_context(args, "reaction-instances-v2")
    command = _parse_command_json(args.rdkit_command_json, "--rdkit-command-json") if args.rdkit_command_json else ()
    result = run_external_stage(context=context, module=ScopeReactionInstanceBuilderV2(ScopeReactionInstanceV2Settings(paths["pair_tasks_v2"], paths["confirmed_structure_pool"], command, args.rdkit_timeout, args.migration_complete)), explicit_inputs={**paths, "rdkit_command": args.rdkit_command_json or "", "migration_complete": str(args.migration_complete).lower()})
    print(json.dumps({"status": result.status.value, "reaction_instances_v2_path": str(context.artifact_dir / "scope_reaction_instance_builder_v2" / "reaction_instances_v2.json"), "issues": result.artifact["issues"]}, ensure_ascii=False))
    return 1 if result.status in {ModuleStatus.FAILED, ModuleStatus.BLOCKED_DEPENDENCY} else 0

def command_export_scope_csv_v2(args: argparse.Namespace) -> int:
    path = args.reaction_instances_v2.resolve()
    if not path.is_file(): raise SystemExit("--reaction-instances-v2 does not exist")
    context = _scope_v2_context(args, "scope-csv-v2")
    result = run_external_stage(context=context, module=ScopeCsvExporterV2(ScopeCsvExportV2Settings(path)), explicit_inputs={"reaction_instances_v2": path})
    print(json.dumps({"status": result.status.value, **result.artifact["data"], "issues": result.artifact["issues"]}, ensure_ascii=False))
    return 1 if result.status in {ModuleStatus.FAILED, ModuleStatus.BLOCKED_DEPENDENCY} else 0


def command_codex_direct_delivery(args: argparse.Namespace) -> int:
    paths = {
        "decisions": args.decisions.resolve(),
        "source_pdf": args.source_pdf.resolve(),
        "release_policy": args.release_policy.resolve(),
    }
    if args.condition_structuring is not None:
        paths["condition_structuring"] = args.condition_structuring.resolve()
    for name, path in paths.items():
        if not path.is_file():
            raise SystemExit(f"--{name.replace('_', '-')} does not exist: {path}")
    config = load_config(args.config.resolve())
    run_id = args.run_id or datetime.now(UTC).strftime("codex-direct-delivery-%Y%m%dT%H%M%SZ")
    context = RunContext(run_id=run_id, run_dir=(args.output_root / run_id).resolve(), config=config)
    result = run_external_stage(
        context=context,
        module=CodexDirectDeliveryExporter(
            CodexDirectDeliverySettings(
                paths["decisions"],
                paths["source_pdf"],
                paths["release_policy"],
                paths.get("condition_structuring"),
            )
        ),
        explicit_inputs=paths,
    )
    print(json.dumps({"run_id": run_id, "status": result.status.value, **result.artifact["data"], "issues": result.artifact["issues"]}, ensure_ascii=False, indent=2))
    if result.status in {ModuleStatus.FAILED, ModuleStatus.BLOCKED_DEPENDENCY}:
        return 1
    # A non-zero exit prevents callers from treating a valid field-level CSV
    # as a completed structure extraction.  The files remain available for
    # review and resumption.
    return 2 if result.status is ModuleStatus.REVIEW_REQUIRED else 0


def command_codex_direct_ocsr(args: argparse.Namespace) -> int:
    paths = {
        "source_pdf": args.source_pdf.resolve(),
        "release_policy": args.release_policy.resolve(),
        "structure_segments": args.structure_segments.resolve(),
        "molscribe_checkpoint": args.molscribe_checkpoint.resolve(),
        "config": args.config.resolve(),
    }
    for name, path in paths.items():
        if not path.is_file():
            raise SystemExit(f"--{name.replace('_', '-')} does not exist: {path}")
    figure_ids = {item.strip() for item in str(args.figures).split(",") if item.strip()}
    segment_ids = {item.strip() for item in str(args.segments).split(",") if item.strip()} if args.segments else None
    command = _parse_command_json(args.molscribe_worker_command_json, "--molscribe-worker-command-json")
    run_id = args.run_id or datetime.now(UTC).strftime("codex-direct-ocsr-%Y%m%dT%H%M%SZ")
    output_dir = (args.output_root / run_id / "artifacts" / "codex_direct_ocsr").resolve()
    try:
        result = collect_raw_molscribe_candidates(
            document_id=str(args.document_id),
            source_pdf=paths["source_pdf"],
            release_policy=paths["release_policy"],
            structure_segments=paths["structure_segments"],
            figure_ids=figure_ids,
            segment_ids=segment_ids,
            worker_command=command,
            checkpoint=paths["molscribe_checkpoint"],
            output_dir=output_dir,
            inference_timeout_seconds=args.model_timeout,
            startup_timeout_seconds=args.molscribe_worker_startup_timeout,
            input_policy=OcsrInputPolicy.from_config(load_config(paths["config"])),
            config_path=paths["config"],
        )
    except DirectOcsrError as exc:
        raise SystemExit(f"CODEX_DIRECT_OCSR_FAILED: {exc}") from exc
    print(json.dumps({
        "run_id": run_id,
        "status": "REVIEW_REQUIRED",
        "completion_status": "RAW_CANDIDATES_REVIEW_REQUIRED",
        "next_required_stage": "CODEX_CHEMICAL_REVIEW_AND_DIRECT_DELIVERY",
        **result,
    }, ensure_ascii=False, indent=2))
    # A raw MolScribe handoff is deliberately non-terminal.  Returning 2
    # makes it impossible for an unattended caller to treat candidate
    # collection as a finished chemistry extraction.
    return 2


def command_reaction_scene(args: argparse.Namespace) -> int:
    paths = {
        "--chemical-semantics": args.chemical_semantics.resolve(),
        "--reaction-topology": args.reaction_topology.resolve(),
        "--multimodal-mapping": args.multimodal_mapping.resolve(),
    }
    if args.paper_evidence_index is not None:
        paths["--paper-evidence-index"] = args.paper_evidence_index.resolve()
    for flag, path in paths.items():
        if not path.is_file():
            raise SystemExit(f"{flag} does not exist: {path}")
    config = load_config(args.config.resolve())
    run_id = args.run_id or datetime.now(UTC).strftime("reaction-scene-%Y%m%dT%H%M%SZ")
    context = RunContext(run_id=run_id, run_dir=(args.output_root / run_id).resolve(), config=config)
    result = run_external_stage(
        context=context,
        module=ReactionSceneBuilder(
            ReactionSceneSettings(
                chemical_semantics_path=paths["--chemical-semantics"],
                reaction_topology_path=paths["--reaction-topology"],
                multimodal_mapping_path=paths["--multimodal-mapping"],
                paper_evidence_index_path=paths.get("--paper-evidence-index"),
            )
        ),
        explicit_inputs={key.lstrip("-").replace("-", "_"): value for key, value in paths.items()},
    )
    payload = result.artifact["data"]
    print(json.dumps({"run_id": run_id, "run_dir": str(context.run_dir), "status": result.status.value, "reaction_scene_path": payload["scene_output_path"], "status_summary": payload["status_summary"], "issues": result.artifact["issues"]}, ensure_ascii=False, indent=2))
    return 1 if result.status in {ModuleStatus.FAILED, ModuleStatus.BLOCKED_DEPENDENCY} else 0


def command_ai_scene_plan(args: argparse.Namespace) -> int:
    if bool(args.planner_command_json) == bool(args.openai_scene_planner):
        raise SystemExit("Specify exactly one of --planner-command-json or --openai-scene-planner.")
    if args.planner_timeout <= 0:
        raise SystemExit("--planner-timeout must be positive.")
    if not 0 <= args.min_instance_confidence <= 1:
        raise SystemExit("--min-instance-confidence must be between 0 and 1.")
    paths = {"--reaction-scene": args.reaction_scene.resolve(), "--reaction-topology": args.reaction_topology.resolve()}
    for flag, path in paths.items():
        if not path.is_file():
            raise SystemExit(f"{flag} does not exist: {path}")
    command = (
        (sys.executable, str((project_root() / "tools" / "local_openai_scene_planner.py").resolve()))
        if args.openai_scene_planner
        else _parse_command_json(args.planner_command_json, "--planner-command-json")
    )
    config = load_config(args.config.resolve())
    run_id = args.run_id or datetime.now(UTC).strftime("ai-scene-plan-%Y%m%dT%H%M%SZ")
    context = RunContext(run_id=run_id, run_dir=(args.output_root / run_id).resolve(), config=config)
    result = run_external_stage(
        context=context,
        module=AiScenePlanner(
            AiScenePlanSettings(
                reaction_scene_path=paths["--reaction-scene"], reaction_topology_path=paths["--reaction-topology"],
                figure_ids=_parse_identifiers(args.figures), min_instance_confidence=args.min_instance_confidence,
            ),
            planner=JsonCommandScenePlanner(command, timeout_seconds=args.planner_timeout),
        ),
        explicit_inputs={
            "reaction_scene": paths["--reaction-scene"], "reaction_topology": paths["--reaction-topology"],
            "planner_command": args.planner_command_json or "OPENAI_SCENE_PLANNER", "planner_timeout_seconds": args.planner_timeout,
            "min_instance_confidence": args.min_instance_confidence,
        },
    )
    payload = result.artifact["data"]
    print(json.dumps({"run_id": run_id, "run_dir": str(context.run_dir), "status": result.status.value, "ai_scene_plan_path": payload["scene_plan_output_path"], "status_summary": payload["status_summary"], "issues": result.artifact["issues"]}, ensure_ascii=False, indent=2))
    return 1 if result.status in {ModuleStatus.FAILED, ModuleStatus.BLOCKED_DEPENDENCY} else 0


def command_structure_segments(args: argparse.Namespace) -> int:
    layout_path = args.document_layout.resolve()
    topology_path = args.reaction_topology.resolve()
    mapping_path = args.multimodal_mapping.resolve()
    for flag, path in (("--document-layout", layout_path), ("--reaction-topology", topology_path), ("--multimodal-mapping", mapping_path)):
        if not path.is_file():
            raise SystemExit(f"{flag} does not exist: {path}")
    scene_path = args.reaction_scene.resolve() if args.reaction_scene is not None else None
    if scene_path is not None and not scene_path.is_file():
        raise SystemExit(f"--reaction-scene does not exist: {scene_path}")
    scene_plan_path = args.ai_scene_plan.resolve() if args.ai_scene_plan is not None else None
    if scene_plan_path is not None and not scene_plan_path.is_file():
        raise SystemExit(f"--ai-scene-plan does not exist: {scene_plan_path}")
    worker_command = _parse_command_json(args.decimer_worker_command_json, "--decimer-worker-command-json") if args.decimer_worker_command_json else ()
    backend_configured = bool(worker_command or args.decimer_command)
    if worker_command and args.decimer_command:
        raise SystemExit("Use either --decimer-worker-command-json or --decimer-command, not both.")
    if args.decimer_command and not args.allow_one_shot_decimer_compatibility:
        raise SystemExit("--decimer-command is compatibility-only; production model runs require --decimer-worker-command-json. Pass --allow-one-shot-decimer-compatibility only for an explicit legacy diagnostic.")
    worker_model_paths = tuple(path.resolve() for path in args.decimer_worker_model_path)
    if worker_command and not worker_model_paths:
        raise SystemExit("--decimer-worker-model-path is required with --decimer-worker-command-json so model weights are fingerprinted.")
    for path in worker_model_paths:
        if not path.exists():
            raise SystemExit(f"--decimer-worker-model-path does not exist: {path}")
    runtime_manifest_path: Path | None = None
    runtime_identity: dict[str, Any] | None = None
    if backend_configured:
        runtime_manifest_path, runtime_identity = _runtime_manifest_identity(
            args.decimer_runtime_manifest,
            "--decimer-runtime-manifest",
        )
    if args.decimer_worker_startup_timeout < 1 or args.decimer_worker_inference_timeout < 1:
        raise SystemExit("DECIMER persistent-worker timeouts must be positive.")
    config = load_config(args.config.resolve())
    run_id = args.run_id or datetime.now(UTC).strftime("structure-segments-%Y%m%dT%H%M%SZ")
    context = RunContext(
        run_id=run_id,
        run_dir=(args.output_root / run_id).resolve(),
        config=config,
        runtime_fingerprints={"decimer_segmentation": runtime_identity} if runtime_identity is not None else {},
    )
    module = DecimerStructureSegmenter(
        SegmentationSettings(
            document_layout_path=layout_path,
            reaction_topology_path=topology_path,
            multimodal_mapping_path=mapping_path,
            reaction_scene_path=scene_path,
            ai_scene_plan_path=scene_plan_path,
            decimer_command=tuple(args.decimer_command),
            decimer_worker_command=worker_command,
            decimer_worker_model_paths=worker_model_paths,
            decimer_runtime_manifest_path=runtime_manifest_path,
            allow_one_shot_compatibility=bool(args.allow_one_shot_decimer_compatibility),
            decimer_worker_startup_timeout_seconds=args.decimer_worker_startup_timeout,
            decimer_worker_inference_timeout_seconds=args.decimer_worker_inference_timeout,
            prefer_ai_scene_plan=args.prefer_ai_scene_plan,
            render_visualization=not args.no_visualization,
            figure_ids=_parse_identifiers(args.figures),
        )
    )
    result = run_external_stage(context=context, module=module, explicit_inputs={"document_layout": layout_path, "reaction_topology": topology_path, "multimodal_mapping": mapping_path, "reaction_scene": scene_path or "", "ai_scene_plan": scene_plan_path or "", "prefer_ai_scene_plan": str(args.prefer_ai_scene_plan).lower(), "decimer_runtime_manifest": runtime_manifest_path or "", "decimer_one_shot_command": tuple(args.decimer_command), "allow_one_shot_decimer_compatibility": bool(args.allow_one_shot_decimer_compatibility), "decimer_worker_command": worker_command, "decimer_worker_model_paths": worker_model_paths, "decimer_worker_startup_timeout_seconds": args.decimer_worker_startup_timeout, "decimer_worker_inference_timeout_seconds": args.decimer_worker_inference_timeout})
    print(json.dumps({"run_id": run_id, "run_dir": str(context.run_dir), "status": result.status.value, "structure_segments_path": result.artifact["data"]["segment_output_path"], "status_summary": result.artifact["data"]["status_summary"], "issues": result.artifact["issues"]}, ensure_ascii=False, indent=2))
    return 1 if result.status in {ModuleStatus.FAILED, ModuleStatus.BLOCKED_DEPENDENCY} else 0


def command_crop_qc(args: argparse.Namespace) -> int:
    segments_path = args.structure_segments.resolve()
    if not segments_path.is_file():
        raise SystemExit(f"--structure-segments does not exist: {segments_path}")
    labels_path = args.figure_labels.resolve() if args.figure_labels is not None else None
    if labels_path is not None and not labels_path.is_file():
        raise SystemExit(f"--figure-labels does not exist: {labels_path}")
    scope_cards_path = args.scope_cards.resolve() if args.scope_cards is not None else None
    if scope_cards_path is not None and not scope_cards_path.is_file():
        raise SystemExit(f"--scope-cards does not exist: {scope_cards_path}")
    scope_card_result_bindings_v2_path = args.scope_card_result_bindings_v2.resolve() if args.scope_card_result_bindings_v2 is not None else None
    if scope_card_result_bindings_v2_path is not None and not scope_card_result_bindings_v2_path.is_file():
        raise SystemExit(f"--scope-card-result-bindings-v2 does not exist: {scope_card_result_bindings_v2_path}")
    scene_path = args.reaction_scene.resolve() if args.reaction_scene is not None else None
    if scene_path is not None and not scene_path.is_file():
        raise SystemExit(f"--reaction-scene does not exist: {scene_path}")
    config = load_config(args.config.resolve())
    run_id = args.run_id or datetime.now(UTC).strftime("crop-qc-%Y%m%dT%H%M%SZ")
    context = RunContext(run_id=run_id, run_dir=(args.output_root / run_id).resolve(), config=config)
    result = run_external_stage(
        context=context,
        module=CropQualityGate(CropQcSettings(structure_segments_path=segments_path, figure_labels_path=labels_path, scope_cards_path=scope_cards_path, scope_card_result_bindings_v2_path=scope_card_result_bindings_v2_path, reaction_scene_path=scene_path, segment_ids=_parse_identifiers(args.segments), bound_scope_segments_only=args.bound_scope_segments_only)),
        explicit_inputs={"structure_segments": segments_path, "figure_labels": labels_path or "", "scope_cards": scope_cards_path or "", "scope_card_result_bindings_v2": scope_card_result_bindings_v2_path or "", "reaction_scene": scene_path or ""},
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
    ocsr_config = config.get("ocsr", {}) if isinstance(config.get("ocsr"), dict) else {}
    if not ocsr_config and isinstance(config.get("release_gate"), dict):
        gate_ocsr = config["release_gate"].get("ocsr")
        ocsr_config = gate_ocsr if isinstance(gate_ocsr, dict) else {}
    run_id = args.run_id or datetime.now(UTC).strftime("ocsr-candidates-%Y%m%dT%H%M%SZ")
    context = RunContext(run_id=run_id, run_dir=(args.output_root / run_id).resolve(), config=config)
    worker_command = _parse_command_json(args.molscribe_worker_command_json, "--molscribe-worker-command-json") if args.molscribe_worker_command_json else ()
    if not worker_command:
        raise SystemExit("MOLSCRIBE_WORKER_UNAVAILABLE: production OCSR requires --molscribe-worker-command-json; one-shot commands/endpoints are not a safe batch scheduler.")
    if args.molscribe_checkpoint is None:
        raise SystemExit("--molscribe-checkpoint is required for the persistent MolScribe worker.")
    molscribe = PersistentMolScribeWorkerAdapter(
        command=worker_command,
        checkpoint_path=args.molscribe_checkpoint,
        inference_timeout_seconds=args.model_timeout,
        startup_timeout_seconds=args.molscribe_worker_startup_timeout or args.model_timeout,
        model_version=args.molscribe_version,
    )
    mode = args.mode or str(ocsr_config.get("mode") or "molscribe_only_with_human_review")
    if mode != "molscribe_only_with_human_review":
        raise SystemExit("MOLSCRIBE_ONLY_OCSR_REQUIRED: production OCSR no longer schedules DECIMER Image Transformer.")
    module = DualOcsrCandidateGenerator(
        OcsrSettings(
            structure_segments_path=segments_path,
            crop_qc_path=crop_qc_path,
            segment_ids=_parse_identifiers(args.segments),
            smoke_segment_id=args.smoke_segment,
            molscribe_variants=_parse_identifiers(args.molscribe_variants),
            decimer_variants=(),
            max_segment_workers=args.max_workers,
            parallel_models=not args.no_model_parallel,
            model_timeout_seconds=args.model_timeout,
            retry_count=args.retries,
            mode=mode,
            primary_model=str(ocsr_config.get("primary_model") or "molscribe"),
            secondary_model=str(ocsr_config.get("secondary_model") or "disabled_by_policy"),
            load_secondary_on_startup=False,
            molscribe_confidence_threshold=float(args.molscribe_confidence_threshold if args.molscribe_confidence_threshold is not None else ocsr_config.get("molscribe_confidence_threshold", 0.65)),
            escalation_source_path=args.escalation_from.resolve() if args.escalation_from is not None else None,
            high_res_source_pdf=args.high_res_source_pdf.resolve() if args.high_res_source_pdf is not None else None,
            input_policy=OcsrInputPolicy.from_config(config),
        ),
        molscribe_adapter=molscribe,
    )
    result = run_external_stage(context=context, module=module, explicit_inputs={"structure_segments": segments_path, "crop_qc": crop_qc_path})
    print(json.dumps({"run_id": run_id, "run_dir": str(context.run_dir), "status": result.status.value, "ocsr_candidates_path": result.artifact["data"]["ocsr_output_path"], "status_summary": result.artifact["data"]["status_summary"], "issues": result.artifact["issues"]}, ensure_ascii=False, indent=2))
    return 1 if result.status in {ModuleStatus.FAILED, ModuleStatus.BLOCKED_DEPENDENCY} else 0


def command_decimer_transformer_smoke(args: argparse.Namespace) -> int:
    """Run only a real, bounded Transformer readiness probe.

    This command intentionally records raw outputs for preflight evidence but
    does not construct a formal OCSR artifact, canonicalise SMILES, or grant
    any structure release.  It is therefore safe to use before the full
    candidate/arbitration chain is configured.
    """

    crops = tuple(Path(item.strip()).resolve() for item in args.crops.split(",") if item.strip())
    if not crops:
        raise SystemExit("--crops must contain at least one crop path")
    missing = [str(path) for path in crops if not path.is_file()]
    if missing:
        raise SystemExit(f"--crops contains missing file(s): {', '.join(missing)}")
    model_root = args.model_root.resolve()
    backend = DecimerTransformerBackend(
        endpoint=args.backend_endpoint,
        command=_parse_command_json(args.backend_command_json, "--backend-command-json"),
        port=args.backend_port,
        timeout_seconds=args.timeout,
        startup_timeout_seconds=args.startup_timeout,
        device=args.device,
        checkpoint_path=model_root,
        handdrawn_checkpoint_path=args.handdrawn_model_root.resolve(),
    )
    rows: list[dict[str, object]] = []
    started = datetime.now(UTC)
    try:
        backend.start()
        for index, crop in enumerate(crops, 1):
            try:
                response = backend.predict(crop, request_id=f"decimer-smoke:{index:03d}")
                raw_smiles = response.get("raw_smiles") if isinstance(response.get("raw_smiles"), str) else None
                success = response.get("status") == "SUCCESS" and bool(raw_smiles and raw_smiles.strip())
                rows.append({"crop_path": str(crop), "input_sha256": sha256_file(crop), "status": "SUCCESS" if success else "FAILED", "raw_smiles": raw_smiles if success else None, "model_version": response.get("engine_version"), "device": response.get("device", args.device), "model_load_count": response.get("model_load_count", backend.model_load_count), "error_code": None if success else str(response.get("error_code") or "MODEL_INFERENCE_FAILED"), "error_message": None if success else str(response.get("error_message") or "DECIMER returned no non-empty SMILES")})
            except Exception as exc:
                rows.append({"crop_path": str(crop), "input_sha256": sha256_file(crop), "status": "FAILED", "raw_smiles": None, "model_version": None, "device": args.device, "model_load_count": backend.model_load_count, "error_code": "MODEL_INFERENCE_FAILED", "error_message": f"{type(exc).__name__}: {exc}"[:500]})
    except Exception as exc:
        for crop in crops:
            rows.append({"crop_path": str(crop), "input_sha256": sha256_file(crop), "status": "FAILED", "raw_smiles": None, "model_version": None, "device": args.device, "model_load_count": backend.model_load_count, "error_code": "MODEL_EXECUTOR_START_FAILED", "error_message": f"{type(exc).__name__}: {exc}"[:500]})
    finally:
        backend.close()
    passed = bool(rows) and all(row["status"] == "SUCCESS" for row in rows)
    output = args.output.resolve()
    payload = {
        "proof_type": "DECIMER_IMAGE_TRANSFORMER_REAL_INFERENCE_SMOKE",
        "status": "SUCCESS" if passed else "FAILED",
        # Compatibility fields make a one-crop proof directly consumable by
        # release preflight; multi-crop proof retains every independent row.
        "input_sha256": rows[0]["input_sha256"] if len(rows) == 1 else None,
        "raw_smiles": rows[0]["raw_smiles"] if len(rows) == 1 and rows[0]["status"] == "SUCCESS" else None,
        "model_root": str(model_root),
        "model_root_sha256": backend.checkpoint_hash,
        "device": args.device,
        "model_load_count": backend.model_load_count,
        "elapsed_seconds": round((datetime.now(UTC) - started).total_seconds(), 6),
        "results": rows,
    }
    atomic_write_json(output, payload)
    print(json.dumps({"status": payload["status"], "output": str(output), "model_load_count": backend.model_load_count, "success_count": sum(row["status"] == "SUCCESS" for row in rows), "total_count": len(rows)}, ensure_ascii=False, indent=2))
    return 0 if passed else 1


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
    }
    if args.reaction_topology is not None:
        source_paths["--reaction-topology"] = args.reaction_topology.resolve()
    if args.multimodal_mapping is not None:
        source_paths["--multimodal-mapping"] = args.multimodal_mapping.resolve()
    if args.reaction_scene is not None:
        source_paths["--reaction-scene"] = args.reaction_scene.resolve()
    if args.symbol_definitions is not None:
        source_paths["--symbol-definitions"] = args.symbol_definitions.resolve()
    if args.ocsr_candidates is not None:
        source_paths["--ocsr-candidates"] = args.ocsr_candidates.resolve()
    structure_abbreviation_registry = getattr(args, "structure_abbreviation_registry", None)
    if structure_abbreviation_registry is not None:
        source_paths["--structure-abbreviation-registry"] = structure_abbreviation_registry.resolve()
    reaction_instances = getattr(args, "reaction_instances", None)
    if reaction_instances is not None:
        source_paths["--reaction-instances"] = reaction_instances.resolve()
    if args.symbol_observations is not None:
        source_paths["--symbol-observations"] = args.symbol_observations.resolve()
    if args.ai_review_decisions is not None:
        source_paths["--ai-review-decisions"] = args.ai_review_decisions.resolve()
    for index, receipt in enumerate(args.ai_review_receipts):
        source_paths[f"--ai-review-receipt[{index}]"] = receipt.resolve()
    if args.backrender_review_decisions is not None:
        source_paths["--backrender-review-decisions"] = args.backrender_review_decisions.resolve()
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
    if args.ai_review_decisions is not None and args.ai_review_receipts:
        raise SystemExit("Use either --ai-review-decisions (legacy) or one or more --ai-review-receipt files, not both.")
    if args.allow_ai_vision_repair_after_visual_mismatch:
        raise SystemExit("AI_GENERATION_ONLY_AFTER_PROGRAM_VALIDATION_FAILURE: visual mismatch must enter the universal-review repair state, not AI generation.")
    arbitration_policy = config.get("structure_arbitration", {}) if isinstance(config.get("structure_arbitration"), dict) else {}
    ai_vision_policy = arbitration_policy.get("ai_vision_candidate_recovery", {}) if isinstance(arbitration_policy.get("ai_vision_candidate_recovery"), dict) else {}
    registry_value = ai_vision_policy.get("abbreviation_registry")
    registry_path = (project_root() / str(registry_value)).resolve() if isinstance(registry_value, str) and registry_value else None
    if registry_path is not None:
        source_paths["--ai-vision-abbreviation-registry"] = registry_path
    run_id = args.run_id or datetime.now(UTC).strftime("structure-arbitrate-%Y%m%dT%H%M%SZ")
    context = RunContext(run_id=run_id, run_dir=(args.output_root / run_id).resolve(), config=config)
    module = StructureCandidateArbitrator(
        ArbitrationSettings(
            crop_qc_path=source_paths["--crop-qc"],
            structure_segments_path=source_paths["--structure-segments"],
            ocsr_candidates_path=source_paths["--ocsr-candidates"],
            reaction_topology_path=source_paths.get("--reaction-topology"),
            multimodal_mapping_path=source_paths.get("--multimodal-mapping"),
            reaction_scene_path=source_paths.get("--reaction-scene"),
            symbol_definitions_path=source_paths.get("--symbol-definitions"),
            symbol_observations_path=source_paths.get("--symbol-observations"),
            ai_vision_proposals_path=source_paths.get("--ai-review-decisions"),
            ai_vision_receipt_paths=tuple(path for flag, path in source_paths.items() if flag.startswith("--ai-review-receipt[")),
            ai_vision_abbreviation_registry_path=registry_path,
            # The legacy arbitrator no longer creates AI structures.  New
            # generation is routed solely through structure-state-machine,
            # after the complete deterministic validation report is present.
            allow_ai_vision_candidate_recovery=False,
            allow_ai_vision_repair_after_visual_mismatch=False,
            audit_existing_ocsr_candidates=args.ai_review_decisions is not None,
            segment_ids=_parse_identifiers(args.segments),
            render_review_images=not args.no_review_images,
        ),
        rdkit_comparator=JsonCommandRdkitComparator(command, timeout_seconds=args.rdkit_timeout),
        ai_reviewer=(
            JsonDecisionFileReviewProvider(args.ai_review_decisions)
            if args.ai_review_decisions is not None
            else ImportedAiVisionProposalReviewer(args.ai_review_receipts)
            if args.ai_review_receipts
            else None
        ),
        backrender_reviewer=JsonDecisionFileBackrenderProvider(args.backrender_review_decisions) if args.backrender_review_decisions is not None else None,
    )
    result = run_external_stage(context=context, module=module, explicit_inputs=source_paths)
    print(json.dumps({"run_id": run_id, "run_dir": str(context.run_dir), "status": result.status.value, "outputs": result.artifact["data"]["outputs"], "status_summary": result.artifact["data"]["status_summary"], "issues": result.artifact["issues"]}, ensure_ascii=False, indent=2))
    return 1 if result.status in {ModuleStatus.FAILED, ModuleStatus.BLOCKED_DEPENDENCY} else 0


def command_rdkit_validate(args: argparse.Namespace) -> int:
    source_paths = {"--resolved-structures": args.resolved_structures.resolve()}
    if args.reaction_topology is not None:
        source_paths["--reaction-topology"] = args.reaction_topology.resolve()
    if args.multimodal_mapping is not None:
        source_paths["--multimodal-mapping"] = args.multimodal_mapping.resolve()
    if args.chemical_semantics is not None:
        source_paths["--chemical-semantics"] = args.chemical_semantics.resolve()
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
            reaction_topology_path=source_paths.get("--reaction-topology"),
            multimodal_mapping_path=source_paths.get("--multimodal-mapping"),
            chemical_semantics_path=source_paths.get("--chemical-semantics"),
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


def command_structure_identity(args: argparse.Namespace) -> int:
    source_paths = {
        "--crop-qc": args.crop_qc.resolve(),
        "--structure-segments": args.structure_segments.resolve(),
        "--ocsr-candidates": args.ocsr_candidates.resolve(),
        "--resolved-structures": args.resolved_structures.resolve(),
        "--validated-structures": args.validated_structures.resolve(),
        "--visual-structure-review": args.visual_structure_review.resolve(),
    }
    optional_paths = {
        "--generator-candidate-store": args.generator_candidate_store,
        "--stereo-evidence": args.stereo_evidence,
        "--structure-label-mapping": args.structure_label_mapping,
        "--multimodal-mapping": args.multimodal_mapping,
        "--prior-confirmation-fingerprints": args.prior_confirmation_fingerprints,
    }
    source_paths.update({flag: path.resolve() for flag, path in optional_paths.items() if path is not None})
    for flag, path in source_paths.items():
        if not path.is_file():
            raise SystemExit(f"{flag} does not exist: {path}")
    config = load_config(args.config.resolve())
    run_id = args.run_id or datetime.now(UTC).strftime("structure-identity-%Y%m%dT%H%M%SZ")
    context = RunContext(run_id=run_id, run_dir=(args.output_root / run_id).resolve(), config=config)
    module = StructureIdentityResolver(
        StructureIdentitySettings(
            crop_qc_path=source_paths["--crop-qc"],
            structure_segments_path=source_paths["--structure-segments"],
            ocsr_candidates_path=source_paths["--ocsr-candidates"],
            generator_candidate_store_path=source_paths.get("--generator-candidate-store"),
            resolved_structures_path=source_paths["--resolved-structures"],
            validated_structures_path=source_paths["--validated-structures"],
            visual_structure_review_path=source_paths["--visual-structure-review"],
            stereo_evidence_path=source_paths.get("--stereo-evidence"),
            structure_label_mapping_path=source_paths.get("--structure-label-mapping"),
            multimodal_mapping_path=source_paths.get("--multimodal-mapping"),
            prior_confirmation_fingerprints_path=source_paths.get("--prior-confirmation-fingerprints"),
            migration_mode=args.migration_mode,
            structure_ids=_parse_identifiers(args.structures),
        )
    )
    result = run_external_stage(context=context, module=module, explicit_inputs=source_paths)
    data = result.artifact["data"]
    print(json.dumps({
        "run_id": run_id, "run_dir": str(context.run_dir), "status": result.status.value,
        "structure_identity_confirmed_count": data["structure_identity_confirmed_count"],
        "connectivity_only_count": data["connectivity_only_count"],
        "structure_output_confirmed_count": data["structure_output_confirmed_count"],
        "release_to_structure_output": data["release_to_structure_output"],
        "evidence_recovery_required_count": data["evidence_recovery_required_count"],
        "confirmed_without_label_count": data["confirmed_without_label_count"],
        "false_release_count": data["false_release_count"], "outputs": data["outputs"],
    }, ensure_ascii=False, indent=2))
    return 1 if result.status in {ModuleStatus.FAILED, ModuleStatus.BLOCKED_DEPENDENCY} else 0


def command_visual_structure_review(args: argparse.Namespace) -> int:
    source_paths = {
        "--validated-structures": args.validated_structures.resolve(),
        "--resolved-structures": args.resolved_structures.resolve(),
        "--structure-segments": args.structure_segments.resolve(),
        "--crop-qc": args.crop_qc.resolve(),
        "--paper-evidence-index": args.paper_evidence_index.resolve(),
    }
    if args.symbol_definitions is not None:
        source_paths["--symbol-definitions"] = args.symbol_definitions.resolve()
    if args.ocsr_candidates is not None:
        source_paths["--ocsr-candidates"] = args.ocsr_candidates.resolve()
    if args.structure_abbreviation_registry is not None:
        source_paths["--structure-abbreviation-registry"] = args.structure_abbreviation_registry.resolve()
    if args.ai_vision_abbreviation_registry is not None:
        source_paths["--ai-vision-abbreviation-registry"] = args.ai_vision_abbreviation_registry.resolve()
    receipt_paths = tuple(path.resolve() for path in args.file_review_receipts)
    for index, receipt_path in enumerate(receipt_paths):
        flag = "--file-review-receipt" if len(receipt_paths) == 1 else f"--file-review-receipt[{index}]"
        source_paths[flag] = receipt_path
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
    reviewer_modes = int(bool(receipt_paths)) + int(args.visual_review_command_json is not None) + int(bool(args.openai_visual_reviewer))
    if reviewer_modes > 1:
        raise SystemExit("Use exactly one of --visual-review-command-json, --openai-visual-reviewer, or --file-review-receipt.")
    review_command = (
        (sys.executable, str((project_root() / "tools" / "local_openai_visual_reviewer.py").resolve()))
        if args.openai_visual_reviewer
        else _parse_command_json(args.visual_review_command_json, "--visual-review-command-json")
        if args.visual_review_command_json
        else ()
    )
    config = load_config(args.config.resolve())
    run_id = args.run_id or datetime.now(UTC).strftime("visual-structure-review-%Y%m%dT%H%M%SZ")
    context = RunContext(run_id=run_id, run_dir=(args.output_root / run_id).resolve(), config=config)
    reviewer = (
        ImportedFileVisualReviewer(receipt_paths)
        if receipt_paths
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
            paper_evidence_index_path=source_paths["--paper-evidence-index"],
            symbol_definitions_path=source_paths.get("--symbol-definitions"),
            structure_ids=_parse_identifiers(args.structures),
            programmatic_connectivity_audit=bool(args.programmatic_connectivity_audit),
            ocsr_candidates_path=source_paths.get("--ocsr-candidates"),
            abbreviation_registry_config_path=source_paths.get("--structure-abbreviation-registry"),
            ai_vision_abbreviation_registry_path=source_paths.get("--ai-vision-abbreviation-registry"),
        ),
        renderer=JsonCommandRdkitStructureRenderer(render_command, timeout_seconds=args.rdkit_timeout),
        reviewer=reviewer,
    )
    result = run_external_stage(context=context, module=module, explicit_inputs=source_paths)
    print(json.dumps({"run_id": run_id, "run_dir": str(context.run_dir), "status": result.status.value, "outputs": result.artifact["data"]["outputs"], "status_summary": result.artifact["data"]["status_summary"], "issues": result.artifact["issues"]}, ensure_ascii=False, indent=2))
    return 1 if result.status in {ModuleStatus.FAILED, ModuleStatus.BLOCKED_DEPENDENCY} else 0


def command_stereo_evidence(args: argparse.Namespace) -> int:
    source_paths = {
        "--document-layout": args.document_layout.resolve(),
        "--chemical-semantics": args.chemical_semantics.resolve(),
        "--multimodal-mapping": args.multimodal_mapping.resolve(),
        "--resolved-structures": args.resolved_structures.resolve(),
        "--validated-structures": args.validated_structures.resolve(),
        "--visual-structure-review": args.visual_structure_review.resolve(),
        "--reaction-topology": args.reaction_topology.resolve(),
    }
    if args.scope_semantics is not None:
        source_paths["--scope-semantics"] = args.scope_semantics.resolve()
    si_paths = tuple(path.resolve() for path in args.si_text)
    si_layout_paths = tuple(path.resolve() for path in args.si_layout)
    source_paths.update({f"--si-layout-{index}": path for index, path in enumerate(si_layout_paths, start=1)})
    source_paths.update({f"--si-text-{index}": path for index, path in enumerate(si_paths, start=1)})
    for flag, path in source_paths.items():
        if not path.is_file():
            raise SystemExit(f"{flag} does not exist: {path}")
    if args.rdkit_python is not None and args.rdkit_audit_command_json is not None:
        raise SystemExit("Use either --rdkit-python or --rdkit-audit-command-json, not both.")
    if args.rdkit_python is not None:
        runner = project_root() / "tools" / "local_rdkit_stereo_audit_runner.py"
        command = (str(args.rdkit_python.resolve()), str(runner.resolve()))
    else:
        command = _parse_command_json(args.rdkit_audit_command_json, "--rdkit-audit-command-json") if args.rdkit_audit_command_json else ()
    if not command:
        raise SystemExit("A fixed RDKit runtime is required: provide --rdkit-python or --rdkit-audit-command-json.")
    config = load_config(args.config.resolve())
    policy = config.get("stereo_evidence", {}) if isinstance(config.get("stereo_evidence"), dict) else {}
    timeout = args.rdkit_timeout if args.rdkit_timeout is not None else int(policy.get("rdkit_audit_timeout_seconds", 60))
    release_policy = config.get("release_policy", {}) if isinstance(config.get("release_policy"), dict) else {}
    stereo_mode = str(release_policy.get("stereochemistry_mode", policy.get("mode", "strict_stereo")))
    require_complete = (stereo_mode != "connectivity_allowed") and not args.allow_connectivity_only_graph
    run_id = args.run_id or datetime.now(UTC).strftime("stereo-evidence-%Y%m%dT%H%M%SZ")
    context = RunContext(run_id=run_id, run_dir=(args.output_root / run_id).resolve(), config=config)
    module = StereoEvidenceResolver(
        StereoEvidenceSettings(
            document_layout_path=source_paths["--document-layout"], chemical_semantics_path=source_paths["--chemical-semantics"], multimodal_mapping_path=source_paths["--multimodal-mapping"],
            resolved_structures_path=source_paths["--resolved-structures"], validated_structures_path=source_paths["--validated-structures"], visual_structure_review_path=source_paths["--visual-structure-review"],
            reaction_topology_path=source_paths["--reaction-topology"], scope_semantics_path=source_paths.get("--scope-semantics"), si_document_layout_paths=si_layout_paths, si_text_paths=si_paths, structure_ids=_parse_identifiers(args.structures), require_complete_stereo_for_graph=require_complete,
        ),
        auditor=JsonCommandStereoAuditor(command, timeout_seconds=timeout),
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


def command_ai_vision_proposal_export(args: argparse.Namespace) -> int:
    try:
        results = AiVisionProposalExporter().export_from_review_queue(
            review_queue_path=args.review_queue,
            package_root=args.package_root,
        )
    except AiProposalExchangeError as exc:
        print(json.dumps({"status": "FAILED", "error_code": exc.code, "error_message": str(exc)}, ensure_ascii=False, indent=2))
        return 1
    print(json.dumps({"status": "EXPORTED", "requests": results}, ensure_ascii=False, indent=2))
    return 0


def command_ai_vision_proposal_import(args: argparse.Namespace) -> int:
    try:
        receipt = AiVisionProposalImporter().import_response(
            package_dir=args.package_dir,
            response_path=args.response,
            receipt_path=args.receipt,
            registry_path=args.registry,
        )
    except AiProposalExchangeError as exc:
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
        "--confirmed-structure-pool": args.confirmed_structure_pool.resolve(),
        "--reaction-topology": args.reaction_topology.resolve(),
        "--multimodal-mapping": args.multimodal_mapping.resolve(),
        "--chemical-semantics": args.chemical_semantics.resolve(),
        "--stereo-evidence": args.stereo_evidence.resolve(),
    }
    if args.symbol_definitions is not None:
        source_paths["--symbol-definitions"] = args.symbol_definitions.resolve()
    reaction_instances = getattr(args, "reaction_instances", None)
    if reaction_instances is not None:
        source_paths["--reaction-instances"] = reaction_instances.resolve()
    if args.document_layout is not None:
        source_paths["--document-layout"] = args.document_layout.resolve()
    if args.entity_registry_config is not None:
        source_paths["--entity-registry-config"] = args.entity_registry_config.resolve()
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
            document_layout_path=source_paths.get("--document-layout"),
            entity_registry_config_path=source_paths.get("--entity-registry-config"),
            confirmed_structure_pool_path=source_paths["--confirmed-structure-pool"],
            stereo_evidence_path=source_paths["--stereo-evidence"],
            symbol_definitions_path=source_paths.get("--symbol-definitions"),
            reaction_instances_path=source_paths.get("--reaction-instances"),
            reaction_ids=_parse_identifiers(args.reactions),
            resume=not args.no_resume,
            force=args.force,
        )
    )
    result = run_external_stage(context=context, module=module, explicit_inputs=source_paths, force=args.force)
    print(json.dumps({"run_id": run_id, "run_dir": str(context.run_dir), "status": result.status.value, "outputs": result.artifact["data"]["outputs"], "graph_status": result.artifact["data"]["graph_status"], "status_summary": result.artifact["data"]["status_summary"], "issues": result.artifact["issues"]}, ensure_ascii=False, indent=2))
    return 1 if result.status in {ModuleStatus.FAILED, ModuleStatus.BLOCKED_DEPENDENCY} else 0


def command_structure_state_machine(args: argparse.Namespace) -> int:
    paths = {
        "--crop-qc": args.crop_qc.resolve(), "--ocsr-candidates": args.ocsr_candidates.resolve(),
        "--resolved-structures": args.resolved_structures.resolve(), "--validated-structures": args.validated_structures.resolve(),
        "--visual-structure-review": args.visual_structure_review.resolve(), "--stereo-evidence": args.stereo_evidence.resolve(),
    }
    if args.candidate_evidence is not None:
        paths["--candidate-evidence"] = args.candidate_evidence.resolve()
    optional_paths = {
        "--structure-identity": args.structure_identity,
        "--generator-receipts": args.generator_receipts,
        "--reviewer-receipts": args.reviewer_receipts,
        "--reviewer-dispatch-manifest": args.reviewer_dispatch_manifest,
        "--prior-state-machine": args.prior_state_machine,
        "--structure-delta": args.structure_delta,
        "--reaction-atom-mapping": args.reaction_atom_mapping,
        "--source-evidence-recovery": args.source_evidence_recovery,
    }
    paths.update({flag: path.resolve() for flag, path in optional_paths.items() if path is not None})
    for flag, path in paths.items():
        if not path.is_file():
            raise SystemExit(f"{flag} does not exist: {path}")
    if args.rdkit_python is not None and not args.rdkit_python.resolve().is_file():
        raise SystemExit(f"--rdkit-python does not exist: {args.rdkit_python.resolve()}")
    config = load_config(args.config.resolve())
    run_id = args.run_id or datetime.now(UTC).strftime("structure-state-machine-%Y%m%dT%H%M%SZ")
    context = RunContext(run_id=run_id, run_dir=(args.output_root / run_id).resolve(), config=config)
    module = StructureStateMachine(
        StructureStateMachineSettings(
            crop_qc_path=paths["--crop-qc"], ocsr_candidates_path=paths["--ocsr-candidates"],
            resolved_structures_path=paths["--resolved-structures"], validated_structures_path=paths["--validated-structures"],
            visual_review_path=paths["--visual-structure-review"], stereo_evidence_path=paths["--stereo-evidence"],
            candidate_evidence_path=paths.get("--candidate-evidence"),
            structure_identity_path=paths.get("--structure-identity"),
            generator_receipts_path=paths.get("--generator-receipts"), reviewer_receipts_path=paths.get("--reviewer-receipts"),
            reviewer_dispatch_manifest_path=paths.get("--reviewer-dispatch-manifest"),
            prior_state_machine_path=paths.get("--prior-state-machine"),
            structure_delta_path=paths.get("--structure-delta"),
            reaction_mapping_path=paths.get("--reaction-atom-mapping"),
            source_evidence_recovery_path=paths.get("--source-evidence-recovery"),
        ),
        stereo_repair_provider=(
            _quality_provider(args.rdkit_python.resolve(), args.rdkit_timeout)
            if args.rdkit_python is not None
            else None
        ),
    )
    result = run_external_stage(context=context, module=module, explicit_inputs=paths)
    data = result.artifact["data"]
    print(json.dumps({"run_id": run_id, "run_dir": str(context.run_dir), "status": result.status.value, "document_status": data["document_status"], "status_summary": data["status_summary"], "formal_release": data["formal_release"], "outputs": data["outputs"]}, ensure_ascii=False, indent=2))
    return 1 if result.status in {ModuleStatus.FAILED, ModuleStatus.BLOCKED_DEPENDENCY} else 0


def command_generator_candidate_import(args: argparse.Namespace) -> int:
    paths = {
        "--resolved-structures": args.resolved_structures.resolve(),
        "--structure-state-machine": args.structure_state_machine.resolve(),
        "--generator-requests": args.generator_requests.resolve(),
        "--generator-receipts": args.generator_receipts.resolve(),
        "--rdkit-python": args.rdkit_python.resolve(),
    }
    for flag, path in paths.items():
        expected = path.exists() if flag == "--generator-requests" else path.is_file()
        if not expected:
            raise SystemExit(f"{flag} does not exist: {path}")
    runner = project_root() / "tools" / "local_rdkit_review_runner.py"
    config = load_config(args.config.resolve())
    run_id = args.run_id or datetime.now(UTC).strftime("generator-candidate-import-%Y%m%dT%H%M%SZ")
    context = RunContext(run_id=run_id, run_dir=(args.output_root / run_id).resolve(), config=config)
    module = GeneratorCandidateImporter(
        GeneratorCandidateImportSettings(
            resolved_structures_path=paths["--resolved-structures"],
            state_machine_path=paths["--structure-state-machine"],
            generator_requests_path=paths["--generator-requests"],
            generator_receipts_path=paths["--generator-receipts"],
        ),
        rdkit_comparator=JsonCommandRdkitComparator(
            (str(paths["--rdkit-python"]), str(runner.resolve())),
            timeout_seconds=args.rdkit_timeout,
        ),
    )
    request_input: object = paths["--generator-requests"]
    if paths["--generator-requests"].is_dir():
        request_input = {
            "path": str(paths["--generator-requests"]),
            "files": {
                item.name: sha256_file(item)
                for item in sorted(paths["--generator-requests"].glob("*.json"))
                if item.is_file()
            },
        }
    explicit = {flag: path for flag, path in paths.items() if flag != "--generator-requests"}
    explicit["--generator-requests"] = request_input
    result = run_external_stage(context=context, module=module, explicit_inputs=explicit)
    data = result.artifact["data"]
    print(json.dumps({
        "run_id": run_id,
        "run_dir": str(context.run_dir),
        "status": result.status.value,
        "document_status": data["document_status"],
        "status_summary": data["status_summary"],
        "release_authority": data["release_authority"],
        "outputs": data["outputs"],
    }, ensure_ascii=False, indent=2))
    return 1 if result.status in {ModuleStatus.FAILED, ModuleStatus.BLOCKED_DEPENDENCY} else 0


def command_local_repair_candidate_import(args: argparse.Namespace) -> int:
    paths = {
        "--resolved-structures": args.resolved_structures.resolve(),
        "--structure-state-machine": args.structure_state_machine.resolve(),
        "--reviewer-requests": args.reviewer_requests.resolve(),
        "--rdkit-python": args.rdkit_python.resolve(),
    }
    for flag, path in paths.items():
        expected = path.exists() if flag == "--reviewer-requests" else path.is_file()
        if not expected:
            raise SystemExit(f"{flag} does not exist: {path}")
    runner = project_root() / "tools" / "local_rdkit_review_runner.py"
    config = load_config(args.config.resolve())
    run_id = args.run_id or datetime.now(UTC).strftime(
        "local-repair-candidate-import-%Y%m%dT%H%M%SZ"
    )
    context = RunContext(
        run_id=run_id,
        run_dir=(args.output_root / run_id).resolve(),
        config=config,
    )
    module = LocalRepairCandidateImporter(
        LocalRepairCandidateImportSettings(
            resolved_structures_path=paths["--resolved-structures"],
            state_machine_path=paths["--structure-state-machine"],
            reviewer_requests_path=paths["--reviewer-requests"],
        ),
        rdkit_comparator=JsonCommandRdkitComparator(
            (
                str(paths["--rdkit-python"]),
                str(runner.resolve()),
            ),
            timeout_seconds=args.rdkit_timeout,
        ),
    )
    request_input: object = paths["--reviewer-requests"]
    if paths["--reviewer-requests"].is_dir():
        request_input = {
            "path": str(paths["--reviewer-requests"]),
            "files": {
                item.name: sha256_file(item)
                for item in sorted(paths["--reviewer-requests"].glob("*.json"))
                if item.is_file()
            },
        }
    explicit = {
        flag: path
        for flag, path in paths.items()
        if flag not in {"--reviewer-requests", "--rdkit-python"}
    }
    explicit["--reviewer-requests"] = request_input
    explicit["--rdkit-python"] = paths["--rdkit-python"]
    result = run_external_stage(
        context=context,
        module=module,
        explicit_inputs=explicit,
    )
    data = result.artifact["data"]
    print(json.dumps({
        "run_id": run_id,
        "run_dir": str(context.run_dir),
        "status": result.status.value,
        "document_status": data["document_status"],
        "status_summary": data["status_summary"],
        "release_authority": data["release_authority"],
        "outputs": data["outputs"],
    }, ensure_ascii=False, indent=2))
    return 1 if result.status in {
        ModuleStatus.FAILED,
        ModuleStatus.BLOCKED_DEPENDENCY,
    } else 0


def _quality_provider(rdkit_python: Path, timeout_seconds: int) -> JsonCommandQualityProvider:
    runner = project_root() / "tools" / "local_rdkit_quality_runner.py"
    return JsonCommandQualityProvider(
        (str(rdkit_python.resolve()), "-X", "utf8", str(runner.resolve())),
        timeout_seconds=timeout_seconds,
    )


def command_structure_delta_validate(args: argparse.Namespace) -> int:
    paths = {"--resolved-structures": args.resolved_structures.resolve(), "--rdkit-python": args.rdkit_python.resolve()}
    if args.candidate_evidence is not None:
        paths["--candidate-evidence"] = args.candidate_evidence.resolve()
    for flag, path in paths.items():
        if not path.is_file():
            raise SystemExit(f"{flag} does not exist: {path}")
    config = load_config(args.config.resolve())
    run_id = args.run_id or datetime.now(UTC).strftime("structure-delta-%Y%m%dT%H%M%SZ")
    context = RunContext(run_id=run_id, run_dir=(args.output_root / run_id).resolve(), config=config)
    module = StructureDeltaValidator(
        StructureDeltaSettings(
            resolved_structures_path=paths["--resolved-structures"],
            candidate_evidence_path=paths.get("--candidate-evidence"),
        ),
        provider=_quality_provider(paths["--rdkit-python"], args.rdkit_timeout),
    )
    result = run_external_stage(context=context, module=module, explicit_inputs=paths)
    data = result.artifact["data"]
    print(json.dumps({
        "run_id": run_id,
        "status": result.status.value,
        "document_status": data["document_status"],
        "status_summary": data["status_summary"],
        "outputs": data["outputs"],
    }, ensure_ascii=False, indent=2))
    return 1 if result.status in {ModuleStatus.FAILED, ModuleStatus.BLOCKED_DEPENDENCY} else 0


def command_reaction_atom_mapping_validate(args: argparse.Namespace) -> int:
    paths = {"--reactions": args.reactions.resolve(), "--rdkit-python": args.rdkit_python.resolve()}
    for flag, path in paths.items():
        if not path.is_file():
            raise SystemExit(f"{flag} does not exist: {path}")
    if not 0 <= args.minimum_mapped_atom_ratio <= 1:
        raise SystemExit("--minimum-mapped-atom-ratio must be between 0 and 1.")
    config = load_config(args.config.resolve())
    run_id = args.run_id or datetime.now(UTC).strftime("reaction-atom-mapping-%Y%m%dT%H%M%SZ")
    context = RunContext(run_id=run_id, run_dir=(args.output_root / run_id).resolve(), config=config)
    module = ReactionAtomMappingValidator(
        ReactionAtomMappingSettings(
            reactions_path=paths["--reactions"],
            minimum_mapped_atom_ratio=args.minimum_mapped_atom_ratio,
            mcs_timeout_seconds=args.mcs_timeout,
        ),
        provider=_quality_provider(paths["--rdkit-python"], args.rdkit_timeout),
    )
    result = run_external_stage(context=context, module=module, explicit_inputs=paths)
    data = result.artifact["data"]
    print(json.dumps({
        "run_id": run_id,
        "status": result.status.value,
        "document_status": data["document_status"],
        "status_summary": data["status_summary"],
        "outputs": data["outputs"],
    }, ensure_ascii=False, indent=2))
    return 1 if result.status in {ModuleStatus.FAILED, ModuleStatus.BLOCKED_DEPENDENCY} else 0


def command_coverage_audit(args: argparse.Namespace) -> int:
    paths = {
        "--target-inventory": args.target_inventory.resolve(),
        "--extraction-records": args.extraction_records.resolve(),
    }
    if args.structure_state_machine is not None:
        paths["--structure-state-machine"] = args.structure_state_machine.resolve()
    for flag, path in paths.items():
        if not path.is_file():
            raise SystemExit(f"{flag} does not exist: {path}")
    config = load_config(args.config.resolve())
    run_id = args.run_id or datetime.now(UTC).strftime("coverage-audit-%Y%m%dT%H%M%SZ")
    context = RunContext(run_id=run_id, run_dir=(args.output_root / run_id).resolve(), config=config)
    module = CoverageAuditor(CoverageAuditSettings(
        target_inventory_path=paths["--target-inventory"],
        extraction_records_path=paths["--extraction-records"],
        structure_state_machine_path=paths.get("--structure-state-machine"),
    ))
    result = run_external_stage(context=context, module=module, explicit_inputs=paths)
    data = result.artifact["data"]
    print(json.dumps({
        "run_id": run_id,
        "status": result.status.value,
        "document_status": data["document_status"],
        "totals": data["totals"],
        "outputs": data["outputs"],
    }, ensure_ascii=False, indent=2))
    return 1 if result.status in {ModuleStatus.FAILED, ModuleStatus.BLOCKED_DEPENDENCY} else 0


def command_condition_structuring(args: argparse.Namespace) -> int:
    path = args.condition_observations.resolve()
    if not path.is_file():
        raise SystemExit(f"--condition-observations does not exist: {path}")
    config = load_config(args.config.resolve())
    run_id = args.run_id or datetime.now(UTC).strftime(
        "condition-structuring-%Y%m%dT%H%M%SZ"
    )
    context = RunContext(
        run_id=run_id,
        run_dir=(args.output_root / run_id).resolve(),
        config=config,
    )
    result = run_external_stage(
        context=context,
        module=ConditionStructuringCompiler(
            ConditionStructuringSettings(observations_path=path)
        ),
        explicit_inputs={"--condition-observations": path},
    )
    print(
        json.dumps(
            {
                "run_id": run_id,
                "status": result.status.value,
                "document_status": result.artifact["data"]["document_status"],
                "record_count": len(result.artifact["data"]["records"]),
                "optimization_record_count": len(
                    result.artifact["data"]["optimization_records"]
                ),
                "outputs": result.artifact["data"]["outputs"],
                "issues": result.artifact["issues"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    if result.status in {ModuleStatus.FAILED, ModuleStatus.BLOCKED_DEPENDENCY}:
        return 1
    return 2 if result.status is ModuleStatus.REVIEW_REQUIRED else 0


def command_condition_observations_import(args: argparse.Namespace) -> int:
    paths = {
        "manifest": args.manifest.resolve(),
        "reaction_records": args.reaction_records.resolve(),
        "source_pdf": args.source_pdf.resolve(),
    }
    for name, path in paths.items():
        if not path.is_file():
            raise SystemExit(f"--{name.replace('_', '-')} does not exist: {path}")
    config = load_config(args.config.resolve())
    run_id = args.run_id or datetime.now(UTC).strftime(
        "condition-observations-%Y%m%dT%H%M%SZ"
    )
    context = RunContext(
        run_id=run_id,
        run_dir=(args.output_root / run_id).resolve(),
        config=config,
    )
    result = run_external_stage(
        context=context,
        module=ConditionObservationImporter(
            ConditionObservationImportSettings(
                manifest_path=paths["manifest"],
                reaction_records_path=paths["reaction_records"],
                source_pdf_path=paths["source_pdf"],
            )
        ),
        explicit_inputs={
            "--manifest": paths["manifest"],
            "--reaction-records": paths["reaction_records"],
            "--source-pdf": paths["source_pdf"],
        },
    )
    print(
        json.dumps(
            {
                "run_id": run_id,
                "status": result.status.value,
                "reaction_record_count": len(
                    result.artifact["data"]["reaction_inventory"]
                ),
                "observation_count": len(result.artifact["data"]["observations"]),
                "output": str(
                    context.artifact_dir
                    / "semantic_condition_observer"
                    / "condition_observations.artifact.json"
                ),
                "issues": result.artifact["issues"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return (
        1
        if result.status in {ModuleStatus.FAILED, ModuleStatus.BLOCKED_DEPENDENCY}
        else 0
    )


def command_source_evidence_recovery_plan(args: argparse.Namespace) -> int:
    state_path = args.structure_state_machine.resolve()
    if not state_path.is_file():
        raise SystemExit(f"--structure-state-machine does not exist: {state_path}")
    source_documents: list[tuple[str, Path]] = [
        *(("MAIN_ARTICLE", path.resolve()) for path in args.main_article),
        *(("SUPPORTING_INFORMATION", path.resolve()) for path in args.supporting_information),
        *(("SOURCE_CONTEXT", path.resolve()) for path in args.source_context),
    ]
    for role, path in source_documents:
        if not path.is_file():
            raise SystemExit(f"{role} source does not exist: {path}")
    config = load_config(args.config.resolve())
    run_id = args.run_id or datetime.now(UTC).strftime("source-evidence-recovery-%Y%m%dT%H%M%SZ")
    context = RunContext(run_id=run_id, run_dir=(args.output_root / run_id).resolve(), config=config)
    module = SourceEvidenceRecoveryPlanner(
        SourceEvidenceRecoveryPlannerSettings(
            structure_state_machine_path=state_path,
            source_documents=tuple(source_documents),
        )
    )
    explicit_inputs: dict[str, object] = {
        "--structure-state-machine": state_path,
        "--source-documents": [
            {"role": role, "path": str(path), "sha256": sha256_file(path)}
            for role, path in source_documents
        ],
    }
    result = run_external_stage(context=context, module=module, explicit_inputs=explicit_inputs)
    data = result.artifact["data"]
    print(json.dumps({
        "run_id": run_id,
        "status": result.status.value,
        "document_status": data["document_status"],
        "request_count": len(data["requests"]),
        "outputs": data["outputs"],
    }, ensure_ascii=False, indent=2))
    return 1 if result.status in {ModuleStatus.FAILED, ModuleStatus.BLOCKED_DEPENDENCY} else 0


def command_source_evidence_recovery_receipt_bundle(args: argparse.Namespace) -> int:
    report = bundle_source_evidence_recovery_receipts(
        requests_path=args.requests,
        receipt_dir=args.receipt_dir,
        output_path=args.output,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def command_reviewer_receipt_bundle(args: argparse.Namespace) -> int:
    report = bundle_reviewer_receipts(
        request_dir=args.request_dir,
        receipt_dir=args.receipt_dir,
        output_path=args.output,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def command_reviewer_request_preflight(args: argparse.Namespace) -> int:
    manifest = preflight_reviewer_requests(
        request_dir=args.request_dir,
        staging_root=args.staging_root,
        output_manifest=args.output_manifest,
    )
    print(json.dumps({
        "contract": manifest["contract"],
        "request_count": manifest["request_count"],
        "dispatch_ready_count": manifest["dispatch_ready_count"],
        "blocked_count": manifest["blocked_count"],
        "staging_root": manifest["staging_root"],
        "output_manifest": str(args.output_manifest.resolve()),
    }, ensure_ascii=False, indent=2))
    return 1 if manifest["blocked_count"] else 0


def command_aho_export(args: argparse.Namespace) -> int:
    paths = {
        "--reaction-graph": args.reaction_graph.resolve(),
        "--graph-build-report": args.graph_build_report.resolve(),
        "--graph-review-queue": args.graph_review_queue.resolve(),
    }
    if args.reference_csv is not None:
        paths["--reference-csv"] = args.reference_csv.resolve()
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
            reference_csv_path=paths.get("--reference-csv"),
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
        entities = [(root / str(config[key])).resolve() for key in ("ligand_registry", "catalyst_registry", "condition_registry")]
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
    if args.command in {*SMOKE_STAGE_PLANS, "smoke-test-matrix"}:
        return command_smoke_harness(args)
    if args.command == "fixture-manifest-rebuild":
        return command_fixture_manifest_rebuild(args)
    if args.command == "structure-crop-real-smoke":
        return command_structure_crop_real_smoke(args)
    if args.command == "instance-structure-real-smoke":
        return command_instance_structure_real_smoke(args)
    if args.command == "instance-structure-real-smoke-finalize":
        return command_instance_structure_real_smoke_finalize(args)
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
    if args.command == "paper-evidence-index":
        return command_paper_evidence_index(args)
    if args.command == "candidate-evidence-bundles":
        return command_candidate_evidence_bundles(args)
    if args.command == "evidence-arbitrate":
        return command_evidence_arbitrate(args)
    if args.command == "reaction-topology":
        return command_reaction_topology(args)
    if args.command == "multimodal-mapping":
        return command_multimodal_mapping(args)
    if args.command == "reaction-scene":
        return command_reaction_scene(args)
    if args.command == "ai-scene-plan":
        return command_ai_scene_plan(args)
    if args.command == "figure-labels":
        return command_figure_labels(args)
    if args.command == "scope-redetect":
        return command_scope_redetect(args)
    if args.command == "scope-crop-refine":
        return command_scope_crop_refine(args)
    if args.command == "scope-semantics":
        return command_scope_semantics(args)
    if args.command == "topology-resume":
        return command_topology_resume(args)
    if args.command == "formal-recovery-resume":
        return command_formal_recovery_resume(args)
    if args.command == "review-resume-status":
        return command_review_resume_status(args)
    if args.command == "partial-results-resume":
        return command_partial_results_resume(args)
    if args.command == "scope-expand": return command_scope_expand(args)
    if args.command == "build-reaction-instances": return command_build_reaction_instances(args)
    if args.command == "export-scope-csv": return command_export_scope_csv(args)
    if args.command == "scope-semantic-attestation-v2": return command_scope_semantic_attestation_v2(args)
    if args.command == "scope-card-result-bindings-v2": return command_scope_card_result_bindings_v2(args)
    if args.command == "scope-semantics-v2": return command_scope_semantics_v2(args)
    if args.command == "multimodal-binding-v2": return command_multimodal_binding_v2(args)
    if args.command == "scope-expand-v2": return command_scope_expand_v2(args)
    if args.command == "build-reaction-instances-v2": return command_build_reaction_instances_v2(args)
    if args.command == "export-scope-csv-v2": return command_export_scope_csv_v2(args)
    if args.command == "codex-direct-delivery": return command_codex_direct_delivery(args)
    if args.command == "codex-direct-ocsr": return command_codex_direct_ocsr(args)
    if args.command == "series-reactions":
        return command_series_reactions(args)
    if args.command == "structure-segments":
        return command_structure_segments(args)
    if args.command == "crop-qc":
        return command_crop_qc(args)
    if args.command == "ocsr-candidates":
        return command_ocsr_candidates(args)
    if args.command == "decimer-transformer-smoke":
        return command_decimer_transformer_smoke(args)
    if args.command == "symbol-observations":
        return command_symbol_observations(args)
    if args.command == "symbol-definitions":
        return command_symbol_definitions(args)
    if args.command == "structure-arbitrate":
        return command_structure_arbitrate(args)
    if args.command == "rdkit-validate":
        return command_rdkit_validate(args)
    if args.command == "structure-identity":
        return command_structure_identity(args)
    if args.command == "visual-structure-review":
        return command_visual_structure_review(args)
    if args.command == "stereo-evidence":
        return command_stereo_evidence(args)
    if args.command == "structure-state-machine":
        return command_structure_state_machine(args)
    if args.command == "generator-candidate-import":
        return command_generator_candidate_import(args)
    if args.command == "local-repair-candidate-import":
        return command_local_repair_candidate_import(args)
    if args.command == "structure-delta-validate":
        return command_structure_delta_validate(args)
    if args.command == "reaction-atom-mapping-validate":
        return command_reaction_atom_mapping_validate(args)
    if args.command == "coverage-audit":
        return command_coverage_audit(args)
    if args.command == "condition-structure":
        return command_condition_structuring(args)
    if args.command == "condition-observations-import":
        return command_condition_observations_import(args)
    if args.command == "source-evidence-recovery-plan":
        return command_source_evidence_recovery_plan(args)
    if args.command == "source-evidence-recovery-receipt-bundle":
        return command_source_evidence_recovery_receipt_bundle(args)
    if args.command == "reviewer-receipt-bundle":
        return command_reviewer_receipt_bundle(args)
    if args.command == "reviewer-request-preflight":
        return command_reviewer_request_preflight(args)
    if args.command == "visual-review-export":
        return command_visual_review_export(args)
    if args.command == "visual-review-import":
        return command_visual_review_import(args)
    if args.command == "ai-vision-proposal-export":
        return command_ai_vision_proposal_export(args)
    if args.command == "ai-vision-proposal-import":
        return command_ai_vision_proposal_import(args)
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
