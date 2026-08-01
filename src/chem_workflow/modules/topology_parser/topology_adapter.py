"""Public-layout -> candidate visual regions -> deterministic reaction topology."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path
import time
from typing import Any

from chem_workflow.interfaces.base_module import ModuleExecution
from chem_workflow.io import atomic_write_json, load_json, sha256_file, sha256_value
from chem_workflow.modules.topology_parser.contract import TopologyParserModule
from chem_workflow.modules.topology_parser.figure_input import FigureInputError, SourceFigure, resolve_figures, resolve_semantic_page_target
from chem_workflow.modules.topology_parser.geometry import (
    arrow_lane_reactants_for_arrow,
    bind_label_observations,
    direction_from_candidate,
    evidence_id,
    nearest_condition_ids,
    normalize_bbox,
    page_bbox,
    role_objects_for_arrow,
)
from chem_workflow.modules.topology_parser.openchemie_adapter import (
    DisabledOpenChemIEImageAdapter,
    JsonCommandOpenChemIEImageAdapter,
    OpenChemIEImageCandidateProvider,
    OpenChemIEMolDetectHttpAdapter,
    PersistentJsonlOpenChemIEImageAdapter,
)
from chem_workflow.statuses.common import ModuleStatus


@dataclass(frozen=True)
class TopologySettings:
    """Explicit standalone inputs; all model work is optional and candidate-only."""

    document_layout_path: Path | None = None
    chemical_semantics_path: Path | None = None
    openchemie_command: tuple[str, ...] = ()
    openchemie_worker_command: tuple[str, ...] = ()
    openchemie_worker_model_paths: tuple[Path, ...] = ()
    openchemie_endpoint: str | None = None
    openchemie_endpoint_manifest_path: Path | None = None
    openchemie_endpoint_manifest_sha256: str | None = None
    openchemie_endpoint_checkpoint_sha256: str | None = None
    openchemie_runtime_manifest_path: Path | None = None
    allow_one_shot_compatibility: bool = False
    openchemie_timeout_seconds: int = 180
    openchemie_startup_timeout_seconds: int = 360
    openchemie_inference_timeout_seconds: int = 180
    render_visualization: bool = True
    prefer_rendered_page_crops: bool = False
    semantic_page_target_fallback: bool = True


class OpenChemIEReactionTopologyParser(TopologyParserModule):
    """Build visual reaction edges without inspecting chemical structures.

    The adapter only reads the project public ``document_layout.json``.  It
    accepts image-model geometry as a candidate signal and requires an explicit
    arrow direction plus bounded side-of-arrow geometry before writing an edge.
    """

    parser_version = "openchemie-topology-adapter-1.3.0"

    def __init__(self, settings: TopologySettings | None = None, *, candidate_provider: OpenChemIEImageCandidateProvider | None = None) -> None:
        self.settings = settings or TopologySettings()
        configured_backends = sum(
            bool(value)
            for value in (
                self.settings.openchemie_worker_command,
                self.settings.openchemie_command,
                self.settings.openchemie_endpoint,
            )
        )
        if candidate_provider is None and configured_backends > 1:
            raise ValueError("Configure only one OpenChemIE image backend: persistent worker, one-shot command, or HTTP endpoint.")
        if candidate_provider is None and configured_backends:
            runtime_manifest = self.settings.openchemie_runtime_manifest_path
            if runtime_manifest is None or not runtime_manifest.resolve().is_file():
                raise ValueError("Configured OpenChemIE image backends require an immutable runtime manifest file.")
        if candidate_provider is None and self.settings.openchemie_command and not self.settings.allow_one_shot_compatibility:
            raise ValueError("The one-shot OpenChemIE image backend requires explicit compatibility opt-in.")
        if candidate_provider is not None:
            self.candidate_provider = candidate_provider
        elif self.settings.openchemie_worker_command:
            self.candidate_provider = PersistentJsonlOpenChemIEImageAdapter(
                self.settings.openchemie_worker_command,
                model_paths=self.settings.openchemie_worker_model_paths,
                startup_timeout_seconds=self.settings.openchemie_startup_timeout_seconds,
                inference_timeout_seconds=self.settings.openchemie_inference_timeout_seconds,
            )
        elif self.settings.openchemie_command:
            self.candidate_provider = JsonCommandOpenChemIEImageAdapter(
                self.settings.openchemie_command,
                self.settings.openchemie_timeout_seconds,
            )
        elif self.settings.openchemie_endpoint:
            self.candidate_provider = OpenChemIEMolDetectHttpAdapter(
                self.settings.openchemie_endpoint,
                self.settings.openchemie_timeout_seconds,
                service_manifest_path=self.settings.openchemie_endpoint_manifest_path,
                expected_service_manifest_sha256=self.settings.openchemie_endpoint_manifest_sha256,
                expected_checkpoint_sha256=self.settings.openchemie_endpoint_checkpoint_sha256,
            )
        else:
            self.candidate_provider = DisabledOpenChemIEImageAdapter()

    def _resolve_layout(self, inputs: dict[str, dict[str, Any]]) -> tuple[dict[str, Any], str | None, str]:
        if self.settings.document_layout_path is not None:
            path = self.settings.document_layout_path.resolve()
            if not path.is_file():
                raise FileNotFoundError(f"Public document_layout.json does not exist: {path}")
            value = load_json(path)
            if value.get("schema_name") == "chem_workflow.document_layout":
                value = value["data"]
            if not isinstance(value, dict):
                raise ValueError("document_layout input must be a JSON object.")
            return value, str(path), sha256_file(path)
        dependency = inputs.get("document_parser")
        if not dependency or not isinstance(dependency.get("data"), dict):
            raise ValueError("Topology parser requires an explicit document_layout.json or document_parser artifact.")
        layout = dependency["data"]
        candidate_path = layout.get("layout_json_path")
        if isinstance(candidate_path, str) and Path(candidate_path).is_file():
            return layout, candidate_path, sha256_file(Path(candidate_path))
        return layout, None, sha256_value(layout)

    def _resolve_semantics(self, inputs: dict[str, dict[str, Any]]) -> tuple[dict[str, Any] | None, str | None, str | None]:
        """Load the shared text contract before any visual candidate search.

        Direct library callers without a semantic artifact retain diagnostic
        topology compatibility, but the formal dependency graph and CLI supply
        this input.  Without it, this module cannot create semantic page
        targets and later Graph gates still reject unanchored topology rows.
        """

        if self.settings.chemical_semantics_path is not None:
            path = self.settings.chemical_semantics_path.resolve()
            if not path.is_file():
                raise FileNotFoundError(f"Public chemical_semantics.json does not exist: {path}")
            value = load_json(path)
            if isinstance(value, dict) and value.get("schema_name") == "chem_workflow.chemical_semantics":
                value = value.get("data")
            if not isinstance(value, dict):
                raise ValueError("chemical_semantics input must be a JSON object.")
            return value, str(path), sha256_file(path)
        dependency = inputs.get("semantic_parser")
        if isinstance(dependency, dict) and isinstance(dependency.get("data"), dict):
            value = dependency["data"]
            candidate_path = value.get("semantic_output_path")
            if isinstance(candidate_path, str) and Path(candidate_path).is_file():
                path = Path(candidate_path)
                return value, str(path), sha256_file(path)
            return value, None, sha256_value(value)
        return None, None, None

    @staticmethod
    def _validate_layout(layout: dict[str, Any]) -> None:
        if not isinstance(layout.get("document_id"), str) or not layout["document_id"].strip():
            raise ValueError("document_layout.json is missing a non-empty document_id.")
        pages = layout.get("pages")
        if not isinstance(pages, list) or not pages:
            raise ValueError("document_layout.json must contain one or more pages.")
        for index, page in enumerate(pages):
            if not isinstance(page, dict) or not isinstance(page.get("page_number"), int):
                raise ValueError(f"document_layout.json page {index} is missing page_number.")
            if not isinstance(page.get("figure_blocks", []), list):
                raise ValueError(f"document_layout.json page {page['page_number']} has a malformed figure_blocks field.")

    @staticmethod
    def _semantic_page_targets(semantics: dict[str, Any] | None) -> list[dict[str, object]]:
        """Group confirmed text events into bounded, public page search targets."""

        if not isinstance(semantics, dict):
            return []
        evidence_page = {
            str(row.get("evidence_id")): int(row["page_number"])
            for row in semantics.get("evidence_records", [])
            if isinstance(row, dict) and isinstance(row.get("evidence_id"), str) and isinstance(row.get("page_number"), int)
        }
        grouped: dict[tuple[int, str], dict[str, object]] = {}
        for event in semantics.get("reaction_events", []):
            if not isinstance(event, dict) or event.get("status") != "TEXT_CONFIRMED":
                continue
            event_id = event.get("event_id")
            reactants = [value for value in event.get("reactant_labels", []) if isinstance(value, str) and value]
            products = [value for value in event.get("product_labels", []) if isinstance(value, str) and value]
            refs = [value for value in event.get("figure_refs", []) if isinstance(value, str) and value]
            evidence_refs = [value for value in event.get("evidence_refs", []) if isinstance(value, str) and value]
            pages = {evidence_page[value] for value in evidence_refs if value in evidence_page}
            if not isinstance(event_id, str) or not reactants or not products or not refs or not pages:
                continue
            for page_number in pages:
                for figure_ref in refs:
                    target = grouped.setdefault(
                        (page_number, figure_ref),
                        {"page_number": page_number, "figure_ref": figure_ref, "event_ids": [], "participant_labels": [], "evidence_refs": []},
                    )
                    target["event_ids"] = list(dict.fromkeys([*target["event_ids"], event_id]))
                    target["participant_labels"] = list(dict.fromkeys([*target["participant_labels"], *reactants, *products]))
                    target["evidence_refs"] = list(dict.fromkeys([*target["evidence_refs"], *evidence_refs]))
        return [grouped[key] for key in sorted(grouped)]

    @staticmethod
    def _figure_evidence_id(figure: SourceFigure) -> str:
        return f"figure-evidence-{sha256_value({'figure_id': figure.figure_id, 'image_sha256': figure.image_sha256})[:16]}"

    @staticmethod
    def _raw_score(candidate: dict[str, object]) -> float | None:
        value = candidate.get("raw_score", candidate.get("score"))
        return float(value) if isinstance(value, (int, float)) else None

    def _structure_objects(
        self,
        *,
        figure: SourceFigure,
        candidates: list[dict[str, object]],
        figure_evidence: str,
        issues: list[dict[str, object]],
    ) -> list[dict[str, object]]:
        result: list[dict[str, object]] = []
        for index, candidate in enumerate(candidates, 1):
            bbox = normalize_bbox(candidate.get("bbox"), candidate.get("coordinate_system"), figure)
            if bbox is None:
                issues.append({"code": "STRUCTURE_CANDIDATE_BBOX_INVALID", "message": "OpenChemIE structure candidate has no usable figure-local bbox.", "severity": "WARNING", "details": {"figure_id": figure.figure_id, "candidate_index": index}})
                continue
            object_id = f"{figure.figure_id}:mol:{index:03d}"
            candidate_evidence = evidence_id("structure", figure, candidate)
            result.append(
                {
                    "structure_object_id": object_id,
                    "figure_id": figure.figure_id,
                    "page_number": figure.page_number,
                    "bbox": [round(value, 4) for value in bbox],
                    "page_bbox": page_bbox(figure, bbox),
                    "coordinate_system": "FIGURE_IMAGE_PX_TOP_LEFT",
                    "detection_source": str(candidate.get("source") or "OpenChemIE"),
                    "raw_score": self._raw_score(candidate),
                    "label_candidates": [],
                    "label_status": "LABEL_UNRESOLVED",
                    "evidence_refs": [figure_evidence, candidate_evidence],
                    "status": "OBJECT_DETECTED",
                }
            )
        bind_label_observations(
            structure_objects=result,
            observations=[],
            figure=figure,
            evidence_for=lambda kind, value: evidence_id(kind, figure, value),
        )
        return result

    def _arrow_objects(
        self,
        *,
        figure: SourceFigure,
        candidates: list[dict[str, object]],
        figure_evidence: str,
        issues: list[dict[str, object]],
    ) -> list[dict[str, object]]:
        result: list[dict[str, object]] = []
        for index, candidate in enumerate(candidates, 1):
            bbox = normalize_bbox(candidate.get("bbox"), candidate.get("coordinate_system"), figure)
            if bbox is None:
                issues.append({"code": "ARROW_CANDIDATE_BBOX_INVALID", "message": "Reaction-arrow candidate has no usable figure-local bbox.", "severity": "WARNING", "details": {"figure_id": figure.figure_id, "candidate_index": index}})
                continue
            direction = direction_from_candidate(candidate)
            result.append(
                {
                    "arrow_id": f"{figure.figure_id}:arrow:{index:03d}",
                    "figure_id": figure.figure_id,
                    "page_number": figure.page_number,
                    "bbox": [round(value, 4) for value in bbox],
                    "page_bbox": page_bbox(figure, bbox),
                    "direction": direction,
                    "detection_source": str(candidate.get("source") or "OpenChemIE"),
                    "raw_score": self._raw_score(candidate),
                    "evidence_refs": [figure_evidence, evidence_id("arrow", figure, candidate)],
                    "status": "ARROW_DETECTED" if direction != "UNKNOWN" else "DIRECTION_UNRESOLVED",
                }
            )
        return result

    def _condition_regions(
        self,
        *,
        figure: SourceFigure,
        candidates: list[dict[str, object]],
        figure_evidence: str,
        issues: list[dict[str, object]],
    ) -> list[dict[str, object]]:
        result: list[dict[str, object]] = []
        for index, candidate in enumerate(candidates, 1):
            bbox = normalize_bbox(candidate.get("bbox"), candidate.get("coordinate_system"), figure)
            if bbox is None:
                issues.append({"code": "CONDITION_CANDIDATE_BBOX_INVALID", "message": "Condition-region candidate has no usable figure-local bbox.", "severity": "WARNING", "details": {"figure_id": figure.figure_id, "candidate_index": index}})
                continue
            text = candidate.get("text")
            result.append(
                {
                    "condition_region_id": f"{figure.figure_id}:condition:{index:03d}",
                    "figure_id": figure.figure_id,
                    "page_number": figure.page_number,
                    "bbox": [round(value, 4) for value in bbox],
                    "page_bbox": page_bbox(figure, bbox),
                    "detection_source": str(candidate.get("source") or "OpenChemIE"),
                    "text": text if isinstance(text, str) and text.strip() else None,
                    "evidence_refs": [figure_evidence, evidence_id("condition", figure, candidate)],
                    "status": "CONDITION_REGION_DETECTED" if isinstance(text, str) and text.strip() else "TEXT_UNAVAILABLE",
                }
            )
        return result

    def _reactions_for_figure(
        self,
        *,
        figure: SourceFigure,
        structures: list[dict[str, object]],
        arrows: list[dict[str, object]],
        conditions: list[dict[str, object]],
        unresolved: list[dict[str, object]],
    ) -> list[dict[str, object]]:
        reactions: list[dict[str, object]] = []
        for arrow in arrows:
            arrow_id = str(arrow["arrow_id"])
            direction = str(arrow["direction"])
            if direction == "UNKNOWN":
                unresolved.append({"kind": "arrow", "object_id": arrow_id, "figure_id": figure.figure_id, "status": "REVIEW_REQUIRED", "reason": "ARROW_DIRECTION_UNRESOLVED", "evidence_refs": list(arrow["evidence_refs"])})
                continue
            arrow_bbox = tuple(float(value) for value in arrow["bbox"])
            reactants = role_objects_for_arrow(structures=structures, arrow_bbox=arrow_bbox, direction=direction, role="REACTANT", figure=figure)
            products = role_objects_for_arrow(structures=structures, arrow_bbox=arrow_bbox, direction=direction, role="PRODUCT", figure=figure)
            reactants = sorted(set(reactants) | set(arrow_lane_reactants_for_arrow(
                structures=structures,
                arrow_bbox=arrow_bbox,
                direction=direction,
                figure=figure,
                excluded_object_ids=set(reactants) | set(products),
            )))
            if not reactants or not products:
                unresolved.append({"kind": "arrow", "object_id": arrow_id, "figure_id": figure.figure_id, "status": "TOPOLOGY_PARTIAL", "reason": "ARROW_SIDE_OBJECT_UNRESOLVED", "evidence_refs": list(arrow["evidence_refs"]), "reactant_object_ids": reactants, "product_object_ids": products})
                continue
            overlap = sorted(set(reactants) & set(products))
            if overlap:
                unresolved.append({"kind": "arrow", "object_id": arrow_id, "figure_id": figure.figure_id, "status": "TOPOLOGY_CONFLICT", "reason": "OBJECT_ASSIGNED_TO_BOTH_ARROW_SIDES", "object_ids": overlap, "evidence_refs": list(arrow["evidence_refs"])})
                continue
            condition_ids = nearest_condition_ids(condition_regions=conditions, arrow_id=arrow_id, arrow_bbox=arrow_bbox, figure=figure)
            reaction_id = f"topology-rxn-{sha256_value({'figure': figure.figure_id, 'arrow': arrow_id, 'reactants': reactants, 'products': products})[:12]}"
            reactions.append(
                {
                    "reaction_id": reaction_id,
                    "figure_id": figure.figure_id,
                    "reactant_object_ids": reactants,
                    "product_object_ids": products,
                    "arrow_ids": [arrow_id],
                    "condition_region_ids": condition_ids,
                    "direction": direction,
                    # This is a deterministic evidence score, never a model score.
                    "confidence": 0.90 if condition_ids else 0.85,
                    "evidence_refs": list(arrow["evidence_refs"]),
                    "status": "TOPOLOGY_CONFIRMED",
                }
            )
        return reactions

    @staticmethod
    def _overlap(first: tuple[float, float, float, float], second: tuple[float, float, float, float]) -> float:
        x0, y0 = max(first[0], second[0]), max(first[1], second[1])
        x1, y1 = min(first[2], second[2]), min(first[3], second[3])
        intersection = max(0.0, x1 - x0) * max(0.0, y1 - y0)
        first_area = max(0.0, first[2] - first[0]) * max(0.0, first[3] - first[1])
        second_area = max(0.0, second[2] - second[0]) * max(0.0, second[3] - second[1])
        union = first_area + second_area - intersection
        return intersection / union if union else 0.0

    def _object_ids_for_regions(self, *, regions: object, structures: list[dict[str, object]], figure: SourceFigure) -> list[str]:
        result: list[str] = []
        if not isinstance(regions, list):
            return result
        for region in regions:
            if not isinstance(region, dict):
                continue
            bbox = normalize_bbox(region.get("bbox"), region.get("coordinate_system"), figure)
            if bbox is None:
                continue
            matches = [
                str(structure["structure_object_id"])
                for structure in structures
                if self._overlap(bbox, tuple(float(value) for value in structure["bbox"])) >= 0.95
            ]
            if len(matches) == 1:
                result.append(matches[0])
        return list(dict.fromkeys(result))

    @staticmethod
    def _connector_bbox(
        structures: list[dict[str, object]], reactant_ids: list[str], product_ids: list[str]
    ) -> tuple[float, float, float, float] | None:
        by_id = {str(item["structure_object_id"]): item for item in structures}
        reactants = [by_id[item] for item in reactant_ids if item in by_id]
        products = [by_id[item] for item in product_ids if item in by_id]
        if not reactants or not products:
            return None
        def midpoint(rows: list[dict[str, object]]) -> tuple[float, float]:
            centers = [((row["bbox"][0] + row["bbox"][2]) / 2, (row["bbox"][1] + row["bbox"][3]) / 2) for row in rows]
            return sum(item[0] for item in centers) / len(centers), sum(item[1] for item in centers) / len(centers)
        rx, ry = midpoint(reactants)
        px, py = midpoint(products)
        if abs(px - rx) >= abs(py - ry):
            y = (ry + py) / 2
            return min(rx, px), y - 2.0, max(rx, px), y + 2.0
        x = (rx + px) / 2
        return x - 2.0, min(ry, py), x + 2.0, max(ry, py)

    def _reaction_model_topologies(
        self,
        *,
        figure: SourceFigure,
        structures: list[dict[str, object]],
        conditions: list[dict[str, object]],
        candidates: list[dict[str, object]],
        figure_evidence: str,
        unresolved: list[dict[str, object]],
    ) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
        arrows: list[dict[str, object]] = []
        reactions: list[dict[str, object]] = []
        for index, candidate in enumerate(candidates, 1):
            reactants = self._object_ids_for_regions(regions=candidate.get("reactants"), structures=structures, figure=figure)
            products = self._object_ids_for_regions(regions=candidate.get("products"), structures=structures, figure=figure)
            direction = str(candidate.get("direction") or "UNKNOWN")
            if not reactants or not products or direction == "UNKNOWN":
                unresolved.append({"kind": "reaction_candidate", "object_id": str(candidate.get("candidate_id") or index), "figure_id": figure.figure_id, "status": "TOPOLOGY_PARTIAL", "reason": "RXNSCRIBE_ROLE_REGIONS_UNRESOLVED", "evidence_refs": [figure_evidence]})
                continue
            physical_bbox = normalize_bbox(candidate.get("arrow_bbox"), candidate.get("arrow_coordinate_system"), figure)
            connector = physical_bbox or self._connector_bbox(structures, reactants, products)
            if connector is None:
                unresolved.append({"kind": "reaction_candidate", "object_id": str(candidate.get("candidate_id") or index), "figure_id": figure.figure_id, "status": "TOPOLOGY_PARTIAL", "reason": "RXNSCRIBE_ARROW_BBOX_UNAVAILABLE", "evidence_refs": [figure_evidence]})
                continue
            arrow_id = f"{figure.figure_id}:rxnscribe-arrow:{index:03d}"
            if physical_bbox is not None:
                reactants = sorted(set(reactants) | set(arrow_lane_reactants_for_arrow(
                    structures=structures,
                    arrow_bbox=physical_bbox,
                    direction=direction,
                    figure=figure,
                    excluded_object_ids=set(reactants) | set(products),
                )))
            candidate_evidence = evidence_id("reaction", figure, candidate)
            arrows.append(
                {
                    "arrow_id": arrow_id,
                    "figure_id": figure.figure_id,
                    "page_number": figure.page_number,
                    "bbox": [round(value, 4) for value in connector],
                    "page_bbox": page_bbox(figure, connector),
                    "direction": direction,
                    "detection_source": str(candidate.get("source") or "OpenChemIE-RxnScribe"),
                    "raw_score": self._raw_score(candidate),
                    "evidence_refs": [figure_evidence, candidate_evidence],
                    "status": "ARROW_DETECTED" if physical_bbox is not None else "ARROW_RELATION_INFERRED",
                }
            )
            # Conditions are not structure objects, so match by their bbox to
            # preserve RxnScribe's per-reaction grouping without OCR text.
            condition_ids = []
            for region in candidate.get("conditions", []) if isinstance(candidate.get("conditions"), list) else []:
                if not isinstance(region, dict):
                    continue
                bbox = normalize_bbox(region.get("bbox"), region.get("coordinate_system"), figure)
                if bbox is None:
                    continue
                matches = [str(item["condition_region_id"]) for item in conditions if self._overlap(bbox, tuple(float(value) for value in item["bbox"])) >= 0.95]
                if len(matches) == 1:
                    condition_ids.append(matches[0])
            status = "TOPOLOGY_CONFIRMED" if physical_bbox is not None else "TOPOLOGY_PARTIAL"
            reaction_id = f"topology-rxn-{sha256_value({'figure': figure.figure_id, 'candidate': candidate.get('candidate_id', index), 'reactants': reactants, 'products': products})[:12]}"
            reactions.append({"reaction_id": reaction_id, "figure_id": figure.figure_id, "reactant_object_ids": reactants, "product_object_ids": products, "arrow_ids": [arrow_id], "condition_region_ids": sorted(set(condition_ids)), "direction": direction, "confidence": 0.85 if physical_bbox is not None else 0.70, "evidence_refs": [figure_evidence, candidate_evidence], "status": status})
            if status != "TOPOLOGY_CONFIRMED":
                unresolved.append({"kind": "reaction", "object_id": reaction_id, "figure_id": figure.figure_id, "status": "TOPOLOGY_PARTIAL", "reason": "RXNSCRIBE_ROLE_RELATION_WITHOUT_PHYSICAL_ARROW_BBOX", "evidence_refs": [figure_evidence, candidate_evidence]})
        return arrows, reactions

    def execute(self, context, inputs: dict[str, dict[str, Any]]) -> ModuleExecution:
        try:
            self._validate_runtime_fingerprints(context)
            return self._execute_with_provider(context, inputs)
        finally:
            close = getattr(self.candidate_provider, "close", None)
            if callable(close):
                close()

    def _validate_runtime_fingerprints(self, context: object) -> None:
        if not (
            self.settings.openchemie_worker_command
            or self.settings.openchemie_command
            or self.settings.openchemie_endpoint
        ):
            return
        manifest = self.settings.openchemie_runtime_manifest_path
        if manifest is None or not manifest.resolve().is_file():
            raise ValueError("Configured OpenChemIE image backend lost its immutable runtime manifest.")
        expected_sha256 = sha256_file(manifest.resolve())
        runtime_fingerprints = getattr(context, "runtime_fingerprints", None)
        for key in ("openchemie", "rxnscribe"):
            identity = runtime_fingerprints.get(key) if isinstance(runtime_fingerprints, dict) else None
            if not isinstance(identity, dict) or identity.get("manifest_sha256") != expected_sha256:
                raise ValueError(f"Configured OpenChemIE image backend requires a matching {key} runtime fingerprint.")

    def _execute_with_provider(self, context, inputs: dict[str, dict[str, Any]]) -> ModuleExecution:
        stage_started = time.perf_counter()
        layout, layout_path, layout_sha256 = self._resolve_layout(inputs)
        self._validate_layout(layout)
        document_id = str(layout["document_id"])
        semantics, semantics_path, semantics_sha256 = self._resolve_semantics(inputs)
        if isinstance(semantics, dict) and semantics.get("document_id") != document_id:
            raise ValueError("chemical_semantics.json and document_layout.json have different document_id values.")
        output_path = context.artifact_dir / self.stage_id / "reaction_topology.json"
        figures, issues = resolve_figures(
            layout,
            context.artifact_dir / self.stage_id,
            prefer_rendered_page_crops=self.settings.prefer_rendered_page_crops,
        )
        semantic_target_by_figure_id: dict[str, dict[str, object]] = {}
        if self.settings.semantic_page_target_fallback:
            for target in self._semantic_page_targets(semantics):
                page_number = target.get("page_number")
                figure_ref = target.get("figure_ref")
                if not isinstance(page_number, int) or not isinstance(figure_ref, str):
                    continue
                target_id = "semantic-page-" + sha256_value(
                    {"document_id": document_id, "page": page_number, "figure_ref": figure_ref, "event_ids": target.get("event_ids", [])}
                )[:16]
                try:
                    figure = resolve_semantic_page_target(
                        layout=layout,
                        page_number=page_number,
                        figure_id=target_id,
                        figure_refs=(figure_ref,),
                        output_dir=context.artifact_dir / self.stage_id,
                    )
                except FigureInputError as exc:
                    issues.append(
                        {
                            "code": exc.code,
                            "message": str(exc),
                            "severity": "WARNING",
                            "details": {**exc.details, "semantic_target": target},
                        }
                    )
                    continue
                figures.append(figure)
                semantic_target_by_figure_id[target_id] = target
        provenance: list[dict[str, object]] = []
        figure_rows: list[dict[str, object]] = []
        structures: list[dict[str, object]] = []
        arrows: list[dict[str, object]] = []
        conditions: list[dict[str, object]] = []
        reactions: list[dict[str, object]] = []
        unresolved: list[dict[str, object]] = []
        backend_rows: list[dict[str, object]] = []

        for figure in figures:
            figure_evidence = self._figure_evidence_id(figure)
            target = semantic_target_by_figure_id.get(figure.figure_id)
            target_evidence = None
            if target is not None:
                target_evidence = "semantic-page-target-" + sha256_value(
                    {"figure_id": figure.figure_id, "event_ids": target.get("event_ids", []), "evidence_refs": target.get("evidence_refs", [])}
                )[:16]
            figure_row = figure.to_schema(figure_evidence)
            if target_evidence is not None:
                figure_row["evidence_refs"] = [figure_evidence, target_evidence]
            figure_rows.append(figure_row)
            provenance.append(
                {
                    "evidence_id": figure_evidence,
                    "producer": self.stage_id,
                    "source_type": "DOCUMENT_LAYOUT_TABLE" if figure.source_block.get("block_type") == "TABLE" else "DOCUMENT_LAYOUT_FIGURE",
                    "source_ref": f"{layout_path or 'document_parser_artifact'}#{figure.figure_id}",
                    "source_hash": layout_sha256,
                    "page": figure.page_number,
                    "bbox": list(figure.page_bbox),
                    "field_paths": ["data.figures", "data.structure_objects", "data.arrow_objects", "data.figure_reactions"],
                    "notes": f"Visual input resolved from public {figure.source_block.get('block_type', 'FIGURE')} block via {figure.image_origin}; topology stage reads no raw MinerU files or PDF.",
                }
            )
            if target is not None and target_evidence is not None:
                provenance.append(
                    {
                        "evidence_id": target_evidence,
                        "producer": self.stage_id,
                        "source_type": "TEXT_SEMANTIC_PAGE_TARGET",
                        "source_ref": semantics_path or "semantic_parser_artifact",
                        "source_hash": semantics_sha256,
                        "page": figure.page_number,
                        "bbox": list(figure.page_bbox),
                        "field_paths": ["data.figures", "data.structure_objects", "data.arrow_objects", "data.figure_reactions"],
                        "notes": "A TEXT_CONFIRMED event supplied the participant-label target set for this whole-page fallback. The page crop remains unclassified until independent visual label binding succeeds.",
                    }
                )
            request = {
                "request_id": "topology-" + sha256_value(
                    {
                        "document_id": document_id,
                        "figure_id": figure.figure_id,
                        "image_sha256": figure.image_sha256,
                    }
                )[:24],
                "figure_id": figure.figure_id,
                "page_number": figure.page_number,
                "image_path": str(figure.image_path),
                "image_sha256": figure.image_sha256,
                "image_width": figure.image_width,
                "image_height": figure.image_height,
                "coordinate_system_required": "FIGURE_IMAGE_PX_TOP_LEFT_OR_NORMALIZED_TOP_LEFT",
                "requested_candidates": ["structure_regions", "arrows", "condition_regions", "label_observations"],
                "caption_text": list(figure.caption_text),
            }
            if target is not None:
                request["semantic_target"] = {
                    "event_ids": list(target.get("event_ids", [])),
                    "participant_labels": list(target.get("participant_labels", [])),
                    "evidence_refs": list(target.get("evidence_refs", [])),
                    "role_source": "TEXT_CONFIRMED_REACTION_EVENT",
                    "arrow_direction_required": False,
                }
            model_result = self.candidate_provider.extract(request)
            backend_rows.append({"figure_id": figure.figure_id, **model_result.backend, "status": model_result.status})
            issues.extend(model_result.issues)
            figure_structures = self._structure_objects(figure=figure, candidates=model_result.structure_regions, figure_evidence=figure_evidence, issues=issues)
            bind_label_observations(
                structure_objects=figure_structures,
                observations=model_result.label_observations,
                figure=figure,
                evidence_for=lambda kind, value: evidence_id(kind, figure, value),
            )
            figure_arrows = self._arrow_objects(figure=figure, candidates=model_result.arrows, figure_evidence=figure_evidence, issues=issues)
            figure_conditions = self._condition_regions(figure=figure, candidates=model_result.condition_regions, figure_evidence=figure_evidence, issues=issues)
            model_arrows, model_reactions = self._reaction_model_topologies(
                figure=figure,
                structures=figure_structures,
                conditions=figure_conditions,
                candidates=model_result.reaction_candidates,
                figure_evidence=figure_evidence,
                unresolved=unresolved,
            )
            figure_arrows.extend(model_arrows)
            structures.extend(figure_structures)
            arrows.extend(figure_arrows)
            conditions.extend(figure_conditions)
            reactions.extend(model_reactions or self._reactions_for_figure(figure=figure, structures=figure_structures, arrows=figure_arrows, conditions=figure_conditions, unresolved=unresolved))
            if figure_structures and not figure_arrows:
                unresolved.append({"kind": "figure", "object_id": figure.figure_id, "figure_id": figure.figure_id, "status": "TOPOLOGY_PARTIAL", "reason": "NO_ARROW_CANDIDATE_FOR_STRUCTURE_BEARING_FIGURE", "evidence_refs": [figure_evidence]})
            if model_result.status not in {"CANDIDATES_AVAILABLE", "CANDIDATES_PARTIAL"}:
                unresolved.append({"kind": "figure", "object_id": figure.figure_id, "figure_id": figure.figure_id, "status": "REVIEW_REQUIRED", "reason": f"OPENCHEMIE_{model_result.status}", "evidence_refs": [figure_evidence]})

        provider_config: dict[str, object] = {}
        config = getattr(self.candidate_provider, "provenance_config", None)
        if callable(config):
            value = config()
            provider_config = value if isinstance(value, dict) else {}
        for structure in structures:
            if structure["label_status"] != "LABEL_RESOLVED":
                unresolved.append({"kind": "structure", "object_id": structure["structure_object_id"], "figure_id": structure["figure_id"], "status": structure["label_status"], "reason": "LOCAL_LABEL_NOT_UNIQUELY_BOUND", "evidence_refs": list(structure["evidence_refs"])})
        if figures and not arrows:
            issues.append({"code": "NO_REACTION_ARROW_CANDIDATES", "message": "No reaction-arrow candidates were returned; structure objects are preserved but no reaction topology is inferred.", "severity": "WARNING", "details": {"figure_count": len(figures)}})

        event_statuses = Counter(str(row["status"]) for row in reactions)
        unresolved_statuses = {str(row.get("status")) for row in unresolved}
        if any(status == "TOPOLOGY_CONFLICT" for status in unresolved_statuses):
            document_status, module_status = "TOPOLOGY_CONFLICT", ModuleStatus.REVIEW_REQUIRED
        elif reactions and not unresolved:
            document_status, module_status = "TOPOLOGY_CONFIRMED", ModuleStatus.SUCCESS
        elif reactions:
            document_status, module_status = "TOPOLOGY_PARTIAL", ModuleStatus.REVIEW_REQUIRED
        elif not figures:
            document_status, module_status = "TOPOLOGY_PARTIAL", ModuleStatus.NO_DATA
        else:
            document_status, module_status = "REVIEW_REQUIRED", ModuleStatus.REVIEW_REQUIRED
        status_summary = Counter({document_status: 1})
        status_summary.update(event_statuses)
        for row in unresolved:
            status_summary[str(row["status"])] += 1

        data: dict[str, object] = {
            "document_id": document_id,
            "source_layout_path": layout_path,
            "source_layout_sha256": layout_sha256,
            "topology_output_path": str(output_path),
            "parser_version": self.parser_version,
            "candidate_backend": {"name": "OpenChemIE", "figure_results": backend_rows, "worker": provider_config},
            "figures": figure_rows,
            "structure_objects": structures,
            "arrow_objects": arrows,
            "condition_regions": conditions,
            "figure_reactions": reactions,
            "unresolved_objects": unresolved,
            "status_summary": dict(sorted(status_summary.items())),
            "document_status": document_status,
        }
        context.prepare()
        atomic_write_json(output_path, data)
        if self.settings.render_visualization and figures:
            from chem_workflow.modules.topology_parser.visualize import render_topology_overlays

            render_topology_overlays(data, context.artifact_dir / self.stage_id / "visualizations")
        return ModuleExecution(
            status=module_status,
            data=data,
            provenance=provenance,
            issues=issues,
            metrics={
                "figure_count": len(figures),
                "structure_object_count": len(structures),
                "arrow_count": len(arrows),
                "condition_region_count": len(conditions),
                "topology_reaction_count": len(reactions),
                "unresolved_object_count": len(unresolved),
                "semantic_page_target_count": len(semantic_target_by_figure_id),
                "stage_elapsed_seconds": round(time.perf_counter() - stage_started, 6),
                "worker_start_count": int(provider_config.get("worker_start_count", 0)),
                "worker_restart_count": int(provider_config.get("worker_restart_count", 0)),
                "worker_request_count": int(provider_config.get("worker_request_count", 0)),
                "worker_failure_count": int(provider_config.get("worker_failure_count", 0)),
            },
        )
