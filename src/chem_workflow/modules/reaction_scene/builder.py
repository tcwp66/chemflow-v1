"""Build a semantic-first scene dispatch before any visual structure work."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
import re
from typing import Any

from jsonschema import Draft202012Validator

from chem_workflow.interfaces.base_module import ModuleExecution
from chem_workflow.io import atomic_write_json, load_json, sha256_file, sha256_value
from chem_workflow.modules.reaction_scene.contract import ReactionSceneModule
from chem_workflow.schemas.common import validate_artifact
from chem_workflow.schemas.paper_evidence_index import (
    PAPER_EVIDENCE_INDEX_DATA_SCHEMA,
    PAPER_EVIDENCE_INDEX_SCHEMA,
)
from chem_workflow.statuses.common import ModuleStatus

SCENE_VERSION = "reaction-scene-builder-1.2.1"

_SCOPE_CUE = re.compile(r"\b(?:scope\s+of|substrate\s+scope|scope\s+of\s+the)\b", re.IGNORECASE)
_TRANSFORMATION_CUE = re.compile(
    r"\b(?:synthetic\s+transformations?|derivati[sz]ation|synthetic\s+application|scale[\s-]?up\s+reaction|gram[\s-]?scale)\b",
    re.IGNORECASE,
)
_MECHANISTIC_CUE = re.compile(
    r"\b(?:mechanistic\s+investigation|proposed\s+mechanism|catalytic\s+cycles?|free\s+energy|\bDFT\b|reaction\s+pathways?|transition\s+state|radical\s+trapping|computational)\b",
    re.IGNORECASE,
)
_CRYSTAL_CUE = re.compile(r"\b(?:crystal\s+structure|x[\s-]?ray|ORTEP|ellipsoid)\b", re.IGNORECASE)
_DISPLAY_REF = re.compile(r"\b(scheme|table|figure)\s*([0-9]+[A-Za-z]?)", re.IGNORECASE)
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True)
class ReactionSceneSettings:
    chemical_semantics_path: Path | None = None
    reaction_topology_path: Path | None = None
    multimodal_mapping_path: Path | None = None
    paper_evidence_index_path: Path | None = None


def _artifact_data(path: Path, schema_name: str) -> dict[str, Any]:
    value = load_json(path)
    if isinstance(value, dict) and value.get("schema_name") == schema_name:
        value = value.get("data")
    if not isinstance(value, dict):
        raise ValueError(f"{path} does not contain a {schema_name} payload.")
    return value


def _validated_paper_index(path: Path) -> dict[str, Any]:
    """Load either a frozen envelope or its complete public projection."""

    value = load_json(path)
    if not isinstance(value, dict):
        raise ValueError(f"{path} does not contain a paper evidence index object.")
    if "schema_name" in value:
        if value.get("schema_name") != "chem_workflow.paper_evidence_index":
            raise ValueError(f"{path} is not a chem_workflow.paper_evidence_index artifact.")
        validate_artifact(value, PAPER_EVIDENCE_INDEX_SCHEMA)
        if value.get("data") != value.get("payload"):
            raise ValueError("paper_evidence_index envelope data/payload mismatch")
        payload = value.get("data")
    else:
        payload = value
        errors = sorted(
            Draft202012Validator(PAPER_EVIDENCE_INDEX_DATA_SCHEMA).iter_errors(payload),
            key=lambda error: tuple(str(item) for item in error.absolute_path),
        )
        if errors:
            first = errors[0]
            location = ".".join(str(item) for item in first.absolute_path) or "<root>"
            raise ValueError(f"paper_evidence_index projection failed frozen schema at {location}: {first.message}")
    if not isinstance(payload, dict):
        raise ValueError("paper_evidence_index payload must be an object")
    return payload


def _required_source_path(value: object, *, field: str) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"paper_evidence_index is missing {field}")
    path = Path(value).resolve()
    if not path.is_file():
        raise ValueError(f"paper_evidence_index {field} does not exist: {path}")
    return path


def _manifest_source(
    manifest: dict[str, Any],
    *,
    name: str,
    indexed_path: Path,
) -> str:
    source_artifacts = manifest.get("source_artifacts")
    if not isinstance(source_artifacts, dict):
        raise ValueError("paper_evidence_index manifest is missing source_artifacts")
    source = source_artifacts.get(name)
    if not isinstance(source, dict):
        raise ValueError(f"paper_evidence_index manifest is missing source_artifacts.{name}")
    stored_path = source.get("path")
    if not isinstance(stored_path, str) or not stored_path.strip():
        raise ValueError(f"paper_evidence_index manifest source_artifacts.{name}.path is missing")
    if Path(stored_path).resolve() != indexed_path:
        raise ValueError(f"paper_evidence_index manifest {name} path does not match its public index")
    stored_hash = source.get("sha256")
    if not isinstance(stored_hash, str) or not _SHA256.fullmatch(stored_hash):
        raise ValueError(f"paper_evidence_index manifest source_artifacts.{name}.sha256 is invalid")
    if sha256_file(indexed_path) != stored_hash:
        raise ValueError(f"paper_evidence_index manifest {name} hash no longer matches its source file")
    return stored_hash


def _paper_index_content_hash(paper_index: dict[str, Any]) -> str:
    return sha256_value({
        "evidence_records": paper_index.get("evidence_records"),
        "compound_registry": paper_index.get("compound_registry"),
        "reaction_registry": paper_index.get("reaction_registry"),
        "abbreviation_registry": paper_index.get("abbreviation_registry"),
        "condition_registry": paper_index.get("condition_registry"),
    })


def _validate_manifest_si_sources(
    *,
    paper_index: dict[str, Any],
    manifest: dict[str, Any],
    indexed_layout: Path,
) -> None:
    """Bind every explicitly associated SI layout and its source identity."""

    public_paths = paper_index.get("source_si_layout_paths")
    source_artifacts = manifest.get("source_artifacts")
    manifest_rows = (
        source_artifacts.get("supporting_information_layouts")
        if isinstance(source_artifacts, dict)
        else None
    )
    if not isinstance(public_paths, list) or not isinstance(manifest_rows, list):
        raise ValueError("paper_evidence_index SI source lists are missing")
    if len(public_paths) != len(manifest_rows):
        raise ValueError("paper_evidence_index SI source list does not match its manifest")

    main_layout = _artifact_data(indexed_layout, "chem_workflow.document_layout")
    main_source_hash = main_layout.get("source_sha256")
    if not isinstance(main_source_hash, str) or not _SHA256.fullmatch(main_source_hash.casefold()):
        main_source_hash = None
    seen_source_hashes: set[str] = set()
    seen_layout_hashes: set[str] = set()
    for position, (public_value, manifest_row) in enumerate(
        zip(public_paths, manifest_rows, strict=True),
        start=1,
    ):
        si_path = _required_source_path(public_value, field=f"source_si_layout_paths[{position - 1}]")
        if not isinstance(manifest_row, dict):
            raise ValueError(f"paper_evidence_index manifest SI row {position} must be an object")
        stored_path = manifest_row.get("path")
        if not isinstance(stored_path, str) or Path(stored_path).resolve() != si_path:
            raise ValueError(f"paper_evidence_index manifest SI row {position} path mismatch")
        stored_layout_hash = manifest_row.get("sha256")
        if not isinstance(stored_layout_hash, str) or not _SHA256.fullmatch(stored_layout_hash):
            raise ValueError(f"paper_evidence_index manifest SI row {position} sha256 is invalid")
        if sha256_file(si_path) != stored_layout_hash:
            raise ValueError(f"paper_evidence_index manifest SI row {position} hash no longer matches its source file")
        if stored_layout_hash in seen_layout_hashes:
            raise ValueError("paper_evidence_index manifest contains duplicate SI layout hashes")
        seen_layout_hashes.add(stored_layout_hash)

        si_layout = _artifact_data(si_path, "chem_workflow.document_layout")
        source_document_id = si_layout.get("document_id")
        source_sha256 = si_layout.get("source_sha256")
        source_file = si_layout.get("source_file")
        if not isinstance(source_document_id, str) or not source_document_id.strip():
            raise ValueError(f"paper_evidence_index SI row {position} source document_id is missing")
        if not isinstance(source_sha256, str) or not _SHA256.fullmatch(source_sha256.casefold()):
            raise ValueError(f"paper_evidence_index SI row {position} source_sha256 is invalid")
        normalized_source_hash = source_sha256.casefold()
        if not isinstance(source_file, str) or not source_file.strip():
            raise ValueError(f"paper_evidence_index SI row {position} source_file is missing")
        if source_document_id.startswith("doc-") and source_document_id != f"doc-{normalized_source_hash[:16]}":
            raise ValueError(f"paper_evidence_index SI row {position} document_id/source_sha256 mismatch")
        if normalized_source_hash == main_source_hash or normalized_source_hash in seen_source_hashes:
            raise ValueError("paper_evidence_index SI source hash is duplicate or aliases the main article")
        seen_source_hashes.add(normalized_source_hash)
        expected_identity = {
            "source_document_id": source_document_id,
            "source_sha256": normalized_source_hash,
            "source_file": source_file,
            "association_authority": "EXPLICIT_CLI_SI_ASSOCIATION",
        }
        for field, expected in expected_identity.items():
            if manifest_row.get(field) != expected:
                raise ValueError(
                    f"paper_evidence_index manifest SI row {position} {field} mismatch"
                )


def _validated_paper_index_manifest(
    paper_index: dict[str, Any],
) -> tuple[Path, Path, dict[str, Any], str, str]:
    """Verify the index projection against its persisted build-time manifest."""

    outputs = paper_index.get("outputs")
    if not isinstance(outputs, dict):
        raise ValueError("paper_evidence_index is missing outputs")
    manifest_path = _required_source_path(
        outputs.get("index_manifest_json"),
        field="outputs.index_manifest_json",
    )
    manifest = load_json(manifest_path)
    if not isinstance(manifest, dict):
        raise ValueError("paper_evidence_index manifest must be a JSON object")
    if manifest.get("document_id") != paper_index.get("document_id"):
        raise ValueError("paper_evidence_index manifest document_id mismatch")
    if manifest.get("index_version") != paper_index.get("index_version"):
        raise ValueError("paper_evidence_index manifest index_version mismatch")
    content_hash = manifest.get("content_hash")
    if not isinstance(content_hash, str) or not _SHA256.fullmatch(content_hash):
        raise ValueError("paper_evidence_index manifest content_hash is invalid")
    if content_hash != _paper_index_content_hash(paper_index):
        raise ValueError("paper_evidence_index registries do not match the manifest content_hash")

    indexed_semantics = _required_source_path(
        paper_index.get("source_chemical_semantics_path"),
        field="source_chemical_semantics_path",
    )
    indexed_layout = _required_source_path(
        paper_index.get("source_document_layout_path"),
        field="source_document_layout_path",
    )
    semantics_hash = _manifest_source(
        manifest,
        name="chemical_semantics",
        indexed_path=indexed_semantics,
    )
    layout_hash = _manifest_source(
        manifest,
        name="document_layout",
        indexed_path=indexed_layout,
    )
    _validate_manifest_si_sources(
        paper_index=paper_index,
        manifest=manifest,
        indexed_layout=indexed_layout,
    )
    return indexed_semantics, indexed_layout, manifest, semantics_hash, layout_hash


def _bind_external_paper_index(
    *,
    paper_index: dict[str, Any],
    semantics: dict[str, Any],
    semantics_path: Path,
) -> None:
    """Bind a standalone index to the exact current semantic/layout inputs."""

    indexed_semantics, indexed_layout, _, manifest_semantics_hash, manifest_layout_hash = (
        _validated_paper_index_manifest(paper_index)
    )
    current_semantics_hash = sha256_file(semantics_path)
    if manifest_semantics_hash != current_semantics_hash or sha256_file(indexed_semantics) != current_semantics_hash:
        raise ValueError("paper_evidence_index was built from a different chemical_semantics file hash")

    current_layout = _required_source_path(
        semantics.get("source_layout_path"),
        field="chemical_semantics.source_layout_path",
    )
    expected_layout_hash = semantics.get("source_layout_sha256")
    if not isinstance(expected_layout_hash, str) or not _SHA256.fullmatch(expected_layout_hash):
        raise ValueError("chemical_semantics is missing a valid source_layout_sha256")
    indexed_layout_hash = sha256_file(indexed_layout)
    current_layout_hash = sha256_file(current_layout)
    if (
        manifest_layout_hash != expected_layout_hash
        or indexed_layout_hash != expected_layout_hash
        or current_layout_hash != expected_layout_hash
    ):
        raise ValueError("paper_evidence_index layout hash does not match current chemical_semantics source layout")


def _bind_dependency_paper_index(
    *,
    paper_index: dict[str, Any],
    semantics: dict[str, Any],
) -> None:
    """Apply the persisted index integrity checks to dependency delivery too."""

    indexed_semantics, indexed_layout, _, _, manifest_layout_hash = _validated_paper_index_manifest(
        paper_index
    )
    if _artifact_data(indexed_semantics, "chem_workflow.chemical_semantics") != semantics:
        raise ValueError("dependency paper_evidence_index was built from different chemical_semantics data")
    expected_layout_hash = semantics.get("source_layout_sha256")
    if not isinstance(expected_layout_hash, str) or not _SHA256.fullmatch(expected_layout_hash):
        raise ValueError("chemical_semantics is missing a valid source_layout_sha256")
    current_layout = _required_source_path(
        semantics.get("source_layout_path"),
        field="chemical_semantics.source_layout_path",
    )
    if (
        manifest_layout_hash != expected_layout_hash
        or sha256_file(indexed_layout) != expected_layout_hash
        or sha256_file(current_layout) != expected_layout_hash
    ):
        raise ValueError("dependency paper_evidence_index layout hash does not match current chemical_semantics")


def _display_key(value: object) -> tuple[str, str] | None:
    if not isinstance(value, str):
        return None
    match = _DISPLAY_REF.search(value)
    if not match:
        return None
    return match.group(1).casefold(), match.group(2)


def _scene_key(value: object) -> tuple[str, str] | None:
    """Accept either a printed display reference or an index ``kind:id``."""

    if isinstance(value, str) and ":" in value:
        kind, identifier = value.split(":", 1)
        if kind.casefold() in {"scheme", "table", "figure"} and re.fullmatch(r"[0-9]+[A-Za-z]?", identifier):
            return kind.casefold(), identifier
    return _display_key(value)


def _refs_for(item: dict[str, Any]) -> set[tuple[str, str]]:
    values = [*item.get("figure_refs", []), *item.get("table_refs", [])]
    return {key for value in values if (key := _display_key(value)) is not None}


class ReactionSceneBuilder(ReactionSceneModule):
    """Route figures using text/caption semantics, never arrow direction."""

    def __init__(self, settings: ReactionSceneSettings) -> None:
        self.settings = settings

    def _inputs(
        self,
        inputs: dict[str, dict[str, Any]],
    ) -> tuple[
        dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any] | None,
        str | None, str | None, str | None, str | None,
    ]:
        if self.settings.chemical_semantics_path is not None:
            semantics_path = self.settings.chemical_semantics_path.resolve()
            semantics = _artifact_data(semantics_path, "chem_workflow.chemical_semantics")
        else:
            semantics = inputs.get("semantic_parser", {}).get("data")
            semantics_path = None
        if self.settings.reaction_topology_path is not None:
            topology_path = self.settings.reaction_topology_path.resolve()
            topology = _artifact_data(topology_path, "chem_workflow.reaction_topology")
        else:
            topology = inputs.get("topology_parser", {}).get("data")
            topology_path = None
        if self.settings.multimodal_mapping_path is not None:
            mapping_path = self.settings.multimodal_mapping_path.resolve()
            mapping = _artifact_data(mapping_path, "chem_workflow.multimodal_mapping")
        else:
            mapping = inputs.get("multimodal_mapper", {}).get("data")
            mapping_path = None
        if self.settings.paper_evidence_index_path is not None:
            paper_index_path = self.settings.paper_evidence_index_path.resolve()
            paper_index = _validated_paper_index(paper_index_path)
            if semantics_path is None:
                raise ValueError("External paper_evidence_index binding requires an explicit chemical_semantics path.")
            _bind_external_paper_index(
                paper_index=paper_index,
                semantics=semantics,
                semantics_path=semantics_path,
            )
        else:
            dependency = inputs.get("paper_evidence_index")
            if isinstance(dependency, dict):
                validate_artifact(dependency, PAPER_EVIDENCE_INDEX_SCHEMA)
                if dependency.get("data") != dependency.get("payload"):
                    raise ValueError("dependency paper_evidence_index envelope data/payload mismatch")
                candidate = dependency.get("data")
                paper_index = candidate if isinstance(candidate, dict) else None
                if paper_index is not None and isinstance(semantics, dict):
                    _bind_dependency_paper_index(
                        paper_index=paper_index,
                        semantics=semantics,
                    )
            else:
                paper_index = None
            paper_index_path = None
        if not all(isinstance(item, dict) for item in (semantics, topology, mapping)):
            raise ValueError("Reaction-scene routing requires public semantic, topology, and multimodal mapping artifacts.")
        document_ids = {
            str(item.get("document_id"))
            for item in (semantics, topology, mapping, paper_index)
            if isinstance(item, dict)
        }
        if len(document_ids) != 1:
            raise ValueError("Reaction-scene inputs have different document_id values.")
        return (
            semantics,
            topology,
            mapping,
            paper_index,
            str(semantics_path) if semantics_path else None,
            str(topology_path) if topology_path else None,
            str(mapping_path) if mapping_path else None,
            str(paper_index_path) if paper_index_path else None,
        )

    def execute(self, context, inputs: dict[str, dict[str, Any]]) -> ModuleExecution:
        (
            semantics,
            topology,
            mapping,
            paper_index,
            semantics_path,
            topology_path,
            mapping_path,
            paper_index_path,
        ) = self._inputs(inputs)
        output_path = context.artifact_dir / self.stage_id / "reaction_scene.json"
        objects_by_figure: dict[str, list[str]] = defaultdict(list)
        for item in topology.get("structure_objects", []):
            if isinstance(item, dict) and isinstance(item.get("figure_id"), str) and isinstance(item.get("structure_object_id"), str):
                objects_by_figure[item["figure_id"]].append(item["structure_object_id"])
        mapped_by_figure: dict[str, list[str]] = defaultdict(list)
        objects_by_id = {
            str(item.get("structure_object_id")): item
            for item in topology.get("structure_objects", [])
            if isinstance(item, dict) and isinstance(item.get("structure_object_id"), str)
        }
        for row in mapping.get("mappings", []):
            if not isinstance(row, dict) or row.get("status") != "MULTIMODAL_CONFIRMED" or row.get("reaction_role") not in {"REACTANT", "PRODUCT"}:
                continue
            object_id = row.get("figure_object_id")
            object_row = objects_by_id.get(str(object_id))
            if object_row is not None:
                mapped_by_figure[str(object_row["figure_id"])].append(str(object_id))

        events_by_ref: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for event in semantics.get("explicit_reaction_events", semantics.get("reaction_events", [])):
            if not isinstance(event, dict) or event.get("status") != "TEXT_CONFIRMED":
                continue
            if not event.get("reactant_labels") or not event.get("product_labels"):
                continue
            for key in _refs_for(event):
                events_by_ref[key].append(event)
        scopes_by_ref: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for template in semantics.get("scope_relation_templates", []):
            if not isinstance(template, dict) or template.get("status") != "SCOPE_RELATION_TEMPLATE_CONFIRMED":
                continue
            for key in _refs_for(template):
                scopes_by_ref[key].append(template)

        # The paper evidence index is a non-releasing fallback universe.  It
        # is consulted only when the semantic parser did not publish a usable
        # display-bound event.  Its TEXT_PARTIAL entities may route a figure
        # into segmentation, but they never assign a structure or release it.
        recovered_by_ref: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        evidence_by_id: dict[str, dict[str, Any]] = {}
        if paper_index is not None:
            evidence_by_id = {
                str(row["evidence_id"]): row
                for row in paper_index.get("evidence_records", [])
                if isinstance(row, dict) and isinstance(row.get("evidence_id"), str)
            }
            for reaction in paper_index.get("reaction_registry", []):
                if (
                    not isinstance(reaction, dict)
                    or reaction.get("status") != "TEXT_PARTIAL"
                    or not str(reaction.get("reaction_entity_id") or "").startswith("evidence-recovered-")
                ):
                    continue
                if not reaction.get("reactant_entities") or not reaction.get("product_entities"):
                    continue
                evidence_ids = [
                    str(value)
                    for value in reaction.get("condition_evidence_ids", [])
                    if isinstance(value, str)
                ]
                if not evidence_ids or any(evidence_id not in evidence_by_id for evidence_id in evidence_ids):
                    continue
                keys: set[tuple[str, str]] = set()
                if (key := _scene_key(reaction.get("scene_id"))) is not None:
                    keys.add(key)
                for key in keys:
                    recovered_by_ref[key].append(reaction)

        figures: list[dict[str, Any]] = []
        unresolved: list[dict[str, Any]] = []
        provenance: list[dict[str, Any]] = []
        for figure in topology.get("figures", []):
            if not isinstance(figure, dict) or not isinstance(figure.get("figure_id"), str) or not isinstance(figure.get("page_number"), int):
                continue
            figure_id = str(figure["figure_id"])
            figure_refs = [str(value) for value in figure.get("figure_refs", []) if isinstance(value, str)]
            keys = {key for ref in figure_refs if (key := _display_key(ref)) is not None}
            events = [event for key in keys for event in events_by_ref.get(key, [])]
            recovered_candidates = [event for key in keys for event in recovered_by_ref.get(key, [])]
            scopes = [template for key in keys for template in scopes_by_ref.get(key, [])]
            caption = " ".join(str(value) for value in figure.get("caption_text", []) if isinstance(value, str))
            # This is a strict fallback.  A current display-bound explicit
            # event wins completely, and an explicit mechanistic/crystal
            # exclusion wins before partial recovery.  In both cases recovery
            # IDs and evidence stay out of the row and its provenance.
            recovered_events = (
                []
                if events or _CRYSTAL_CUE.search(caption) or _MECHANISTIC_CUE.search(caption)
                else recovered_candidates
            )
            all_objects = sorted(set(objects_by_figure.get(figure_id, [])))
            mapped = sorted(set(mapped_by_figure.get(figure_id, [])))
            evidence_refs = [str(value) for value in figure.get("evidence_refs", []) if isinstance(value, str)]
            event_ids = sorted({str(event["event_id"]) for event in events if isinstance(event.get("event_id"), str)})
            event_ids.extend(
                sorted({
                    str(event["reaction_entity_id"])
                    for event in recovered_events
                    if isinstance(event.get("reaction_entity_id"), str)
                })
            )
            event_ids = sorted(set(event_ids))
            scope_ids = sorted({str(template["scope_relation_template_id"]) for template in scopes if isinstance(template.get("scope_relation_template_id"), str)})
            for item in [*events, *scopes]:
                evidence_refs.extend(str(value) for value in item.get("evidence_refs", []) if isinstance(value, str))
            for item in recovered_events:
                evidence_refs.extend(str(value) for value in item.get("condition_evidence_ids", []) if isinstance(value, str))
            if events:
                kind, selection, ocsr, ai_recovery, reasons = "REACTION_SCENE", "SELECTED_FOR_SEGMENTATION", True, True, ["TEXT_REACTION_EVENT_BOUND_TO_DISPLAY_REFERENCE"]
            elif _CRYSTAL_CUE.search(caption):
                kind, selection, ocsr, ai_recovery, reasons = "CRYSTAL_OR_XRD_SCENE", "EXCLUDED_FROM_SEGMENTATION", False, False, ["CRYSTAL_OR_XRD_CAPTION"]
            elif _MECHANISTIC_CUE.search(caption):
                kind, selection, ocsr, ai_recovery, reasons = "MECHANISTIC_SCENE", "EXCLUDED_FROM_SEGMENTATION", False, False, ["MECHANISTIC_OR_COMPUTATIONAL_CAPTION"]
            elif recovered_events:
                kind, selection, ocsr, ai_recovery, reasons = "REACTION_SCENE", "SELECTED_FOR_SEGMENTATION", True, True, ["EVIDENCE_INDEX_REACTION_RECOVERY", "NON_RELEASING_RECOVERY_REQUIRES_REVIEW"]
            elif scopes or _SCOPE_CUE.search(caption):
                kind, selection, ocsr, ai_recovery, reasons = "SCOPE_SCENE", "SELECTED_FOR_SEGMENTATION", True, True, ["SCOPE_TEMPLATE_SEMANTICS" if scopes else "SCOPE_CAPTION_SEMANTICS"]
            elif _TRANSFORMATION_CUE.search(caption):
                # The caption, rather than visual arrow direction, is the
                # semantic basis for allowing a derivatization/scale-up scene
                # to reach crop QC.  It grants no identities, roles, or
                # release decision.
                kind, selection, ocsr, ai_recovery, reasons = "REACTION_SCENE", "SELECTED_FOR_SEGMENTATION", True, True, ["TRANSFORMATION_CAPTION_SEMANTICS"]
            elif mapped:
                kind, selection, ocsr, ai_recovery, reasons = "REACTION_SCENE", "SELECTED_FOR_SEGMENTATION", True, True, ["MULTIMODAL_ROLE_BINDING"]
            else:
                kind, selection, ocsr, ai_recovery, reasons = "UNRESOLVED_CHEMICAL_SCENE", "REVIEW_REQUIRED", False, False, ["NO_SEMANTIC_SCENE_EVIDENCE"]
            selected_ids = all_objects if selection == "SELECTED_FOR_SEGMENTATION" else []
            row = {
                "figure_id": figure_id,
                "page_number": int(figure["page_number"]),
                "figure_refs": figure_refs,
                "scene_kind": kind,
                "selection_status": selection,
                "ocsr_eligible": ocsr,
                "ai_recovery_eligible": ai_recovery,
                "selected_structure_object_ids": selected_ids,
                "excluded_structure_object_ids": [item for item in all_objects if item not in selected_ids],
                "semantic_event_ids": event_ids,
                "scope_template_ids": scope_ids,
                "evidence_refs": list(dict.fromkeys(evidence_refs)) or [f"reaction-scene:{figure_id}"],
                "decision_reasons": reasons,
            }
            figures.append(row)
            if recovered_events and not events:
                unresolved.append({"figure_id": figure_id, "reason": "EVIDENCE_INDEX_RECOVERY_REQUIRES_REVIEW", "evidence_refs": row["evidence_refs"]})
            elif selection == "REVIEW_REQUIRED":
                unresolved.append({"figure_id": figure_id, "reason": reasons[0], "evidence_refs": row["evidence_refs"]})
            recovery_source_hash = None
            if recovered_events and paper_index is not None:
                recovery_source_hash = (
                    sha256_file(Path(paper_index_path))
                    if paper_index_path is not None
                    else sha256_value(paper_index)
                )
            provenance.append({
                "evidence_id": f"reaction-scene:{figure_id}",
                "producer": self.stage_id,
                "source_type": "EVIDENCE_INDEX_RECOVERY_ROUTING" if recovered_events and not events else "TEXT_CAPTION_AND_SEMANTIC_ROUTING",
                "source_ref": str(paper_index_path or "paper_evidence_index") if recovered_events and not events else str(topology_path or figure_id),
                "source_hash": recovery_source_hash,
                "page": int(figure["page_number"]),
                "bbox": figure.get("page_bbox") if isinstance(figure.get("page_bbox"), list) else None,
                "field_paths": ["data.figures"],
                "notes": (
                    "Source-bound paper evidence recovered a non-releasing reaction universe entry; the scene remains review-required and physical arrows do not assign participant roles."
                    if recovered_events and not events
                    else "Scene eligibility is derived from text/caption semantics; physical arrows are not used to assign participant roles."
                ),
            })
        summary = Counter(str(row["selection_status"]) for row in figures)
        selected_count = sum(row["selection_status"] == "SELECTED_FOR_SEGMENTATION" for row in figures)
        status = "NO_ELIGIBLE_SCENES" if not selected_count else ("REVIEW_REQUIRED" if unresolved else "SCENE_READY")
        data = {
            "document_id": str(semantics["document_id"]),
            "source_chemical_semantics_path": semantics_path,
            "source_reaction_topology_path": topology_path,
            "source_multimodal_mapping_path": mapping_path,
            "scene_output_path": str(output_path.resolve()),
            "scene_version": SCENE_VERSION,
            "figures": figures,
            "unresolved_figures": unresolved,
            "status_summary": dict(sorted(summary.items())),
            "document_status": status,
        }
        atomic_write_json(output_path, data)
        module_status = ModuleStatus.NO_DATA if not selected_count else (ModuleStatus.REVIEW_REQUIRED if unresolved else ModuleStatus.SUCCESS)
        return ModuleExecution(status=module_status, data=data, provenance=provenance, metrics={"figure_count": len(figures), "selected_figure_count": selected_count, "excluded_figure_count": sum(row["selection_status"] == "EXCLUDED_FROM_SEGMENTATION" for row in figures), "unresolved_figure_count": len(unresolved), "evidence_index_recovered_scene_count": sum("EVIDENCE_INDEX_REACTION_RECOVERY" in row["decision_reasons"] for row in figures)})
