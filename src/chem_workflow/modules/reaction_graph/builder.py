"""Program-first construction of the final evidence-gated Reaction Graph."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
import re
from typing import Any

from chem_workflow.config import load_config
from chem_workflow.interfaces.base_module import ModuleExecution
from chem_workflow.io import atomic_write_json, load_json, sha256_file, sha256_value
from chem_workflow.modules.entity_registry import EntityRegistry
from chem_workflow.modules.reaction_graph.conditions import build_condition_bundle
from chem_workflow.modules.reaction_graph.contract import ReactionGraphModule
from chem_workflow.modules.reaction_graph.identity import build_compound_identity_registry
from chem_workflow.modules.reaction_graph.integrity import validate_graph_integrity
from chem_workflow.modules.reaction_graph.participant import bind_reaction_participants
from chem_workflow.modules.reaction_graph.routes import build_routes
from chem_workflow.modules.reaction_instances_v2.preflight import CONTRACT_MISMATCH, validate_v2_artifact
from chem_workflow.schemas.scope_instances_v2 import REACTION_INSTANCES_V2_SCHEMA_NAME
from chem_workflow.statuses.common import ModuleStatus


GRAPH_BUILDER_VERSION = "reaction-graph-builder-1.3.1"
_RESOLVED_SYMBOL_STATUSES = {"RESOLVED", "RESOLVED_FROM_TEXT"}
_ALLOWED_VISUAL_STATUS = {"VISUAL_REVIEW_PASS", "VISUAL_CONNECTIVITY_MATCH"}
_SCOPE_VALUES = {"TARGET_REACTION", "SUBSTRATE_SCOPE", "OPTIMIZATION", "SYNTHETIC_STEP", "CONTROL_EXPERIMENT", "MECHANISTIC", "CATALYTIC_CYCLE", "UNKNOWN"}
_DOI_PATTERN = re.compile(r"\b10\.\d{4,9}/[^\s\"<>]+", re.IGNORECASE)


@dataclass(frozen=True)
class ReactionGraphSettings:
    validated_structures_path: Path
    validated_reactions_path: Path
    visual_reviews_path: Path
    resolved_structures_path: Path
    reaction_topology_path: Path
    multimodal_mapping_path: Path
    chemical_semantics_path: Path
    # This is an explicit public artifact input, not a dereference of the
    # semantic artifact's historical source path.  It lets AHO metadata retain
    # a DOI that is actually present in the normalized paper text.
    document_layout_path: Path | None = None
    # The formal CLI requires this artifact.  Keeping the field optional in
    # the Python API preserves read-only compatibility with historical tests,
    # while a supplied pool becomes an additional hard graph gate.
    confirmed_structure_pool_path: Path | None = None
    stereo_evidence_path: Path | None = None
    symbol_definitions_path: Path | None = None
    reaction_instances_path: Path | None = None
    # A controlled registry is optional at the library boundary.  The CLI
    # supplies the project registry so that all production graph runs record
    # its resources in their fingerprint and provenance.
    entity_registry_config_path: Path | None = None
    reaction_ids: tuple[str, ...] = ()
    resume: bool = True
    force: bool = False


def _data(path: Path) -> dict[str, Any]:
    value = load_json(path)
    if not isinstance(value, dict):
        raise ValueError(f"Expected a JSON object: {path}")
    data = value.get("data", value)
    if not isinstance(data, dict):
        raise ValueError(f"Expected a public data object: {path}")
    return data


def _unique(values: list[object]) -> list[str]:
    return list(dict.fromkeys(str(item) for item in values if isinstance(item, str) and item))


def _safe(value: str) -> str:
    return "".join(char if char.isalnum() or char in {"-", "_", ":"} else "_" for char in value)


def _controlled_entity_registry(config_path: Path) -> tuple[EntityRegistry, dict[str, Path]]:
    """Load only explicitly configured, DOI-bound external structures.

    The registry is a controlled resource rather than a public artifact, so
    it is never passed through ``_data``.  Every component is nevertheless
    included in the graph fingerprint/provenance.  A malformed registry
    stops the graph build; a missing *binding* does not, because that name is
    safely represented as text-only evidence downstream.
    """
    resolved_config = config_path.resolve()
    if not resolved_config.is_file():
        raise FileNotFoundError(f"entity_registry_config does not exist: {resolved_config}")
    config = load_config(resolved_config).get("entity_registry")
    if not isinstance(config, dict):
        raise ValueError("ENTITY_REGISTRY_CONFIG_SECTION_MISSING")
    root = resolved_config.parents[1]
    try:
        entity_paths = [
            (root / str(config[key])).resolve()
            for key in ("ligand_registry", "catalyst_registry", "condition_registry")
        ]
        bindings_path = (root / str(config["doi_bindings"])).resolve()
    except KeyError as exc:
        raise ValueError(f"ENTITY_REGISTRY_CONFIG_PATH_MISSING:{exc.args[0]}") from exc
    resources = {
        "entity_registry_config": resolved_config,
        "entity_registry_ligands": entity_paths[0],
        "entity_registry_catalysts": entity_paths[1],
        "entity_registry_conditions": entity_paths[2],
        "entity_registry_doi_bindings": bindings_path,
    }
    for name, path in resources.items():
        if not path.is_file():
            raise FileNotFoundError(f"{name} does not exist: {path}")
    registry = EntityRegistry(entity_paths, bindings_path)
    validation = registry.validate()
    if not validation.valid:
        raise ValueError(f"ENTITY_REGISTRY_INVALID:{','.join(validation.errors)}")
    return registry, resources


class ReactionGraphBuilder(ReactionGraphModule):
    """Build only a graph; it never fixes upstream structure or text evidence."""

    def __init__(self, settings: ReactionGraphSettings) -> None:
        self.settings = settings

    def execute(self, context, inputs: dict[str, dict[str, Any]]) -> ModuleExecution:
        del inputs
        paths = {
            "validated_structures": self.settings.validated_structures_path.resolve(),
            "validated_reactions": self.settings.validated_reactions_path.resolve(),
            "visual_reviews": self.settings.visual_reviews_path.resolve(),
            "resolved_structures": self.settings.resolved_structures_path.resolve(),
            "reaction_topology": self.settings.reaction_topology_path.resolve(),
            "multimodal_mapping": self.settings.multimodal_mapping_path.resolve(),
            "chemical_semantics": self.settings.chemical_semantics_path.resolve(),
        }
        if self.settings.confirmed_structure_pool_path is not None:
            paths["confirmed_structure_pool"] = self.settings.confirmed_structure_pool_path.resolve()
        if self.settings.stereo_evidence_path is None:
            raise ValueError("stereo_evidence_path is required: ReactionGraphBuilder cannot make an independent stereochemistry release decision.")
        paths["stereo_evidence"] = self.settings.stereo_evidence_path.resolve()
        if self.settings.symbol_definitions_path is not None:
            paths["symbol_definitions"] = self.settings.symbol_definitions_path.resolve()
        if self.settings.reaction_instances_path is not None:
            paths["reaction_instances"] = self.settings.reaction_instances_path.resolve()
        if self.settings.document_layout_path is not None:
            paths["document_layout"] = self.settings.document_layout_path.resolve()
        for name, path in paths.items():
            if not path.is_file():
                raise FileNotFoundError(f"{name} public JSON does not exist: {path}")
        entity_registry: EntityRegistry | None = None
        registry_paths: dict[str, Path] = {}
        if self.settings.entity_registry_config_path is not None:
            entity_registry, registry_paths = _controlled_entity_registry(self.settings.entity_registry_config_path)
        if "reaction_instances" in paths:
            preflight = validate_v2_artifact(paths["reaction_instances"], REACTION_INSTANCES_V2_SCHEMA_NAME)
            if preflight["status"] != "PASS":
                return ModuleExecution(
                    status=ModuleStatus.FAILED,
                    data=self.empty_data(),
                    issues=[{
                        "code": CONTRACT_MISMATCH,
                        "message": "ReactionGraphBuilder accepts Scope reaction instances only through reaction_instances_v2.",
                        "severity": "ERROR",
                        "details": preflight,
                    }],
                )
        context.prepare()
        artifact_dir = context.artifact_dir / self.stage_id
        cache_path = artifact_dir / "graph_build_checkpoint.json"
        fingerprint_paths = {**paths, **registry_paths}
        fingerprint = sha256_value({"inputs": {name: sha256_file(path) for name, path in fingerprint_paths.items()}, "reaction_ids": self.settings.reaction_ids, "version": GRAPH_BUILDER_VERSION})
        if self.settings.resume and not self.settings.force and cache_path.is_file():
            cached = load_json(cache_path)
            if isinstance(cached, dict) and cached.get("fingerprint") == fingerprint and isinstance(cached.get("data"), dict):
                cached_data = cached["data"]
                cached_status = ModuleStatus.SUCCESS if cached_data.get("graph_status") == "GRAPH_COMPLETE" else ModuleStatus.REVIEW_REQUIRED if cached_data.get("reaction_nodes") else ModuleStatus.NO_DATA
                return ModuleExecution(status=cached_status, data=cached_data, provenance=cached_data.get("graph_provenance", []), metrics={"checkpoint_hit": True})
        source = {name: _data(path) for name, path in paths.items()}
        document_ids = {str(value["document_id"]) for value in source.values() if isinstance(value.get("document_id"), str) and value["document_id"]}
        if len(document_ids) != 1:
            raise ValueError("Reaction Graph inputs must share exactly one document_id.")
        document_id = document_ids.pop()
        document_doi = self._document_doi(source.get("document_layout", {}))
        output_paths = {
            "reaction_graph": artifact_dir / "reaction_graph.json",
            "graph_build_report": artifact_dir / "graph_build_report.json",
            "graph_review_queue": artifact_dir / "graph_review_queue.json",
        }
        records, preregistered_queue = self._structure_records(source)
        # Supplying the isolated v2 Scope contract selects the formal Scope
        # entrance.  The legacy validated-reaction branch is then audit input
        # only: it must not create a second, v1-derived formal graph beside
        # v2 instances.  This preserves the hard contract boundary while the
        # raw legacy artifacts remain available for provenance and review.
        v2_scope_mode = "reaction_instances" in source
        formal = [] if v2_scope_mode else [record for record in records.values() if record["formal_eligible"]]
        identity = build_compound_identity_registry(formal)
        compound_nodes = list(identity.compound_nodes)
        node_by_structure_id = dict(identity.node_by_structure_id)
        formal_node_by_label: dict[str, set[str]] = defaultdict(set)
        for node in compound_nodes:
            for label in node.get("aliases", []):
                if isinstance(label, str) and label:
                    formal_node_by_label[label.casefold()].add(node["node_id"])
        placeholders_by_structure: dict[str, str] = {}
        review_queue: list[dict[str, Any]] = list(preregistered_queue)
        for conflict in identity.conflicts:
            review_queue.append(self._queue("COMPOUND_IDENTITY", "identity", [conflict["status"]], [], [], conflict.get("evidence_refs", []), "Resolve identity/stereo conflict; do not merge automatically."))
        topology_by_reaction = {str(item["reaction_id"]): item for item in source["reaction_topology"].get("figure_reactions", []) if isinstance(item, dict) and isinstance(item.get("reaction_id"), str)}
        topology_condition_regions = {str(item["condition_region_id"]): item for item in source["reaction_topology"].get("condition_regions", []) if isinstance(item, dict) and isinstance(item.get("condition_region_id"), str)}
        mappings_by_object: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for item in source["multimodal_mapping"].get("mappings", []):
            if isinstance(item, dict) and isinstance(item.get("figure_object_id"), str):
                mappings_by_object[str(item["figure_object_id"])].append(item)
        provisional_by_reaction_id: dict[str, dict[str, Any]] = {}
        for item in source["multimodal_mapping"].get("provisional_reactions", []):
            if not isinstance(item, dict):
                continue
            if isinstance(item.get("topology_reaction_id"), str):
                provisional_by_reaction_id[str(item["topology_reaction_id"])] = item
            if item.get("scene_kind") == "SEMANTIC_SCENE" and isinstance(item.get("provisional_reaction_id"), str):
                provisional_by_reaction_id[str(item["provisional_reaction_id"])] = item
        events_by_id = {str(item["event_id"]): item for item in source["chemical_semantics"].get("reaction_events", []) if isinstance(item, dict) and isinstance(item.get("event_id"), str)}
        reaction_rows = [item for item in source["validated_reactions"].get("validated_reactions", source["validated_reactions"].get("reactions", [])) if isinstance(item, dict) and isinstance(item.get("reaction_id"), str)]
        if self.settings.reaction_ids:
            requested = set(self.settings.reaction_ids)
            reaction_rows = [item for item in reaction_rows if item["reaction_id"] in requested]
        reaction_candidates: list[dict[str, Any]] = []
        relations = list(identity.relations)
        if not v2_scope_mode:
            for validated_reaction in sorted(reaction_rows, key=lambda item: str(item["reaction_id"])):
                reaction, local_relations, local_queue, new_placeholders = self._build_reaction(
                    validated_reaction=validated_reaction,
                    records=records,
                    topology=topology_by_reaction.get(str(validated_reaction["reaction_id"])),
                    condition_regions=topology_condition_regions,
                    mappings_by_object=mappings_by_object,
                    provisional=provisional_by_reaction_id.get(str(validated_reaction["reaction_id"])),
                    events_by_id=events_by_id,
                    node_by_structure_id=node_by_structure_id,
                    formal_node_by_label=formal_node_by_label,
                    compound_nodes=compound_nodes,
                    placeholders_by_structure=placeholders_by_structure,
                )
                reaction_candidates.append(reaction)
                relations.extend(local_relations)
                review_queue.extend(local_queue)
                compound_nodes.extend(new_placeholders)
        if "reaction_instances" in source:
            extra_nodes, extra_reactions, extra_relations, extra_queue = self._scope_instance_rows(
                source["reaction_instances"], document_doi=document_doi, entity_registry=entity_registry,
            )
            compound_nodes.extend(extra_nodes)
            reaction_candidates.extend(extra_reactions)
            relations.extend(extra_relations)
            review_queue.extend(extra_queue)
        reaction_nodes, relations, duplicate_count = self._merge_duplicate_events(reaction_candidates, relations)
        routes, route_relations = build_routes(reaction_nodes)
        relations.extend(route_relations)
        for route in routes:
            if route["route_type"] == "REVIEW_REQUIRED":
                review_queue.append(self._queue("ROUTE", route["route_id"], ["UNEXPLAINED_GRAPH_CYCLE"], route["intermediate_node_ids"], route["ordered_reaction_ids"], route["evidence_refs"], "Classify the cycle explicitly as CATALYTIC_CYCLE or split the route."))
        integrity = validate_graph_integrity(compound_nodes=compound_nodes, reaction_nodes=reaction_nodes, relations=relations)
        for item in integrity:
            review_queue.append(self._queue("GRAPH_INTEGRITY", str(item["object_id"]), [str(item["code"])], [str(value) for value in item.get("related_node_ids", []) if isinstance(value, str)], [], _unique(item.get("evidence_refs", [])), "Repair upstream evidence/binding; graph builder cannot repair it."))
        self._dedupe_queue(review_queue)
        graph_provenance = self._input_provenance(fingerprint_paths)
        status_summary = Counter(node["node_status"] for node in compound_nodes)
        status_summary.update(node["export_status"] for node in reaction_nodes)
        status_summary.update(item["blocking_statuses"][0] for item in review_queue if item.get("blocking_statuses"))
        ready_count = sum(item["export_status"] == "READY_FOR_EXPORT" for item in reaction_nodes)
        if reaction_nodes and ready_count == len(reaction_nodes) and not review_queue:
            graph_status, module_status = "GRAPH_COMPLETE", ModuleStatus.SUCCESS
        elif any("NODE_IDENTITY_CONFLICT" in item.get("blocking_statuses", []) for item in review_queue):
            graph_status, module_status = "NODE_IDENTITY_CONFLICT", ModuleStatus.REVIEW_REQUIRED
        elif any("PROVENANCE_INCOMPLETE" in item.get("blocking_statuses", []) for item in review_queue):
            graph_status, module_status = "PROVENANCE_INCOMPLETE", ModuleStatus.REVIEW_REQUIRED
        elif any("VISUAL_REVIEW_INCOMPLETE" in item.get("blocking_statuses", []) for item in review_queue):
            graph_status, module_status = "VISUAL_REVIEW_INCOMPLETE", ModuleStatus.REVIEW_REQUIRED
        elif reaction_nodes or review_queue:
            graph_status, module_status = "GRAPH_PARTIAL", ModuleStatus.REVIEW_REQUIRED
        else:
            graph_status, module_status = "GRAPH_PARTIAL", ModuleStatus.NO_DATA
        graph_id = f"reaction-graph:{document_id}"
        legacy_nodes, legacy_edges = self._legacy_projection(compound_nodes, reaction_nodes)
        report = self._report(
            document_id=document_id,
            graph_id=graph_id,
            compound_nodes=compound_nodes,
            reaction_nodes=reaction_nodes,
            routes=routes,
            review_queue=review_queue,
            identity_merge_count=identity.merge_count,
            duplicate_event_merge_count=duplicate_count,
            graph_status=graph_status,
        )
        graph_data = {
            "graph_id": graph_id,
            "document_id": document_id,
            "graph_builder_version": GRAPH_BUILDER_VERSION,
            "source_paths": {name: str(path) for name, path in fingerprint_paths.items()},
            "compound_nodes": compound_nodes,
            "reaction_nodes": reaction_nodes,
            "relations": relations,
            "routes": routes,
            "graph_status": graph_status,
            "graph_provenance": graph_provenance,
            "outputs": {name: str(path.resolve()) for name, path in output_paths.items()},
            "status_summary": dict(sorted(status_summary.items())),
            "nodes": legacy_nodes,
            "edges": legacy_edges,
        }
        atomic_write_json(output_paths["reaction_graph"], graph_data)
        atomic_write_json(output_paths["graph_build_report"], report)
        atomic_write_json(output_paths["graph_review_queue"], {"document_id": document_id, "graph_id": graph_id, "queue": review_queue})
        atomic_write_json(cache_path, {"fingerprint": fingerprint, "data": graph_data})
        issues = [
            {"code": item["blocking_statuses"][0], "message": "Graph object is blocked from formal export.", "severity": "WARNING", "details": {"object_type": item["object_type"], "object_id": item["object_id"]}}
            for item in review_queue
            if item.get("blocking_statuses")
        ]
        return ModuleExecution(
            status=module_status,
            data=graph_data,
            provenance=graph_provenance,
            issues=issues,
            metrics={"compound_node_count": len(compound_nodes), "reaction_node_count": len(reaction_nodes), "ready_for_export_count": ready_count, "review_queue_count": len(review_queue), "route_count": len(routes)},
        )

    def _structure_records(self, source: dict[str, dict[str, Any]]) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
        visual_by_id = {str(item["structure_id"]): item for item in source["visual_reviews"].get("reviews", []) if isinstance(item, dict) and isinstance(item.get("structure_id"), str)}
        resolved_by_id = {str(item["structure_id"]): item for item in source["resolved_structures"].get("structures", []) if isinstance(item, dict) and isinstance(item.get("structure_id"), str)}
        stereo_by_id = {str(item["structure_id"]): item for item in source["stereo_evidence"].get("records", []) if isinstance(item, dict) and isinstance(item.get("structure_id"), str)}
        pool_by_structure = {
            str(item["structure_object_id"]): item
            for item in source.get("confirmed_structure_pool", {}).get("structures", [])
            if isinstance(item, dict) and isinstance(item.get("structure_object_id"), str)
        }
        symbols_by_segment: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for item in source.get("symbol_definitions", {}).get("definitions", []):
            if isinstance(item, dict) and isinstance(item.get("segment_id"), str):
                symbols_by_segment[str(item["segment_id"])].append(item)
        records: dict[str, dict[str, Any]] = {}
        queue: list[dict[str, Any]] = []
        for validated in source["validated_structures"].get("validated_structures", source["validated_structures"].get("structures", [])):
            if not isinstance(validated, dict) or not isinstance(validated.get("structure_id"), str):
                continue
            structure_id = str(validated["structure_id"])
            visual = visual_by_id.get(structure_id)
            resolved = resolved_by_id.get(structure_id, {})
            stereo = stereo_by_id.get(structure_id)
            pooled = pool_by_structure.get(structure_id)
            segment_id = str(validated.get("segment_id") or structure_id)
            definitions = symbols_by_segment.get(segment_id, [])
            symbol_conflict = any(str(item.get("status") or "UNRESOLVED") not in _RESOLVED_SYMBOL_STATUSES or str(item.get("role") or "") == "DUMMY_ATOM" for item in definitions)
            symbol_status = "SYMBOL_CONFLICT" if symbol_conflict else "SYMBOL_RESOLVED" if definitions else "NOT_APPLICABLE"
            messages = [item for item in validated.get("validation_messages", []) if isinstance(item, dict)]
            marker = any(item.get("code") in {"WILDCARD_ATOM_PRESENT", "UNRESOLVED_SYMBOL_DEFINITION", "RADICAL_ELECTRONS_PRESENT"} for item in messages)
            visual_status = str(visual.get("review_status")) if isinstance(visual, dict) else "VISUAL_REVIEW_INCOMPLETE"
            connectivity_ok = validated.get("release_connectivity") is True and validated.get("connectivity_status") == "CONNECTIVITY_VALID"
            visual_ok = isinstance(visual, dict) and visual_status in _ALLOWED_VISUAL_STATUS and visual.get("release_to_graph") is True
            arbitration_ok = validated.get("input_gate_status") == "ACCEPTED" and bool(resolved)
            evidence = _unique([*validated.get("evidence_refs", []), *(visual.get("evidence_refs", []) if isinstance(visual, dict) else []), *resolved.get("evidence_refs", []), *(stereo.get("evidence_refs", []) if isinstance(stereo, dict) else [])])
            stereo_status = str(stereo.get("stereo_status")) if isinstance(stereo, dict) else "STEREO_EVIDENCE_MISSING"
            stereo_graph_ok = isinstance(stereo, dict) and stereo.get("release_to_graph") is True
            stereo_export_ok = isinstance(stereo, dict) and stereo.get("release_to_csv") is True
            pool_ok = "confirmed_structure_pool" not in source or (
                isinstance(pooled, dict)
                and pooled.get("structure_identity_status") == "STRUCTURE_IDENTITY_CONFIRMED"
                and pooled.get("release_connectivity") is True
                and pooled.get("release_stereo") is True
            )
            formal = connectivity_ok and visual_ok and arbitration_ok and pool_ok and not symbol_conflict and not marker and stereo_export_ok and bool(evidence)
            record = {
                **validated,
                "structure_id": structure_id,
                "segment_id": segment_id,
                # The stereo gate is the sole downstream authority. Do not
                # inherit an older validator-side stereo flag here.
                "stereo_status": stereo_status,
                "visual_review_status": visual_status,
                "symbol_status": symbol_status,
                "source_reaction_role": resolved.get("reaction_role") if isinstance(resolved.get("reaction_role"), str) else None,
                "stereo_evidence_status": stereo_status,
                "stereo_release_to_graph": stereo_graph_ok,
                "stereo_release_to_csv": stereo_export_ok,
                "structure_identity_status": pooled.get("structure_identity_status") if isinstance(pooled, dict) else "LEGACY_POOL_NOT_PROVIDED",
                "evidence_refs": evidence,
                "formal_eligible": formal,
                "formal_blockers": [
                    *([] if connectivity_ok else ["RDKIT_CONNECTIVITY_NOT_RELEASED"]),
                    *([] if visual_ok else ["VISUAL_REVIEW_INCOMPLETE"]),
                    *([] if arbitration_ok else ["ARBITRATION_OR_REVIEW_INCOMPLETE"]),
                    *([] if pool_ok else ["STRUCTURE_IDENTITY_NOT_CONFIRMED"]),
                    *([] if not symbol_conflict else ["SYMBOL_DEFINITION_CONFLICT"]),
                    *([] if not marker else ["MARKUSH_DUMMY_OR_RADICAL_PRESENT"]),
                    *([] if isinstance(stereo, dict) else ["STEREO_EVIDENCE_MISSING"]),
                    *([] if stereo_graph_ok else ["STEREO_UNRESOLVED"]),
                    *([] if stereo_export_ok else ["STEREO_NOT_RELEASED_FOR_CSV"]),
                    *([] if evidence else ["PROVENANCE_INCOMPLETE"]),
                ],
            }
            records[structure_id] = record
            if not formal:
                queue.append(self._queue("STRUCTURE", structure_id, record["formal_blockers"] or ["PLACEHOLDER_UNRESOLVED"], [], [], evidence, "Resolve upstream structure/visual/symbol evidence before formal graph release."))
        return records, queue

    def _placeholder(self, spec: dict[str, Any], records: dict[str, dict[str, Any]], placeholders_by_structure: dict[str, str]) -> dict[str, Any] | None:
        structure_id = str(spec["structure_id"])
        if structure_id in placeholders_by_structure:
            return None
        placeholders_by_structure[structure_id] = f"placeholder:{_safe(structure_id)}"
        record = records.get(structure_id, {})
        stereo_only = record.get("stereo_release_to_graph") is True and record.get("stereo_release_to_csv") is False and record.get("release_connectivity") is True
        return {
            "node_id": placeholders_by_structure[structure_id],
            "structure_id": structure_id,
            "segment_id": spec.get("segment_id") if isinstance(spec.get("segment_id"), str) else record.get("segment_id") if isinstance(record.get("segment_id"), str) else None,
            "compound_label": spec.get("compound_label") if isinstance(spec.get("compound_label"), str) else record.get("compound_label") if isinstance(record.get("compound_label"), str) else None,
            "canonical_smiles_isomeric": None,
            "canonical_smiles_connectivity": record.get("canonical_smiles_connectivity") if stereo_only and isinstance(record.get("canonical_smiles_connectivity"), str) else None,
            "inchi": None,
            "inchikey": None,
            "molecular_formula": record.get("molecular_formula") if stereo_only and isinstance(record.get("molecular_formula"), str) else None,
            "formal_charge": record.get("formal_charge") if stereo_only and isinstance(record.get("formal_charge"), int) else None,
            "component_type": str(record.get("component_type") or "UNRESOLVED"),
            "connectivity_status": str(record.get("connectivity_status") or "CONNECTIVITY_NOT_EVALUATED"),
            "stereo_status": str(record.get("stereo_evidence_status") or "STEREO_UNRESOLVED") if stereo_only else str(record.get("stereo_status") or "STEREO_NOT_EVALUATED"),
            "visual_review_status": str(record.get("visual_review_status") or "VISUAL_REVIEW_INCOMPLETE"),
            "symbol_status": str(record.get("symbol_status") or "NOT_APPLICABLE"),
            "aliases": [value for value in [spec.get("compound_label"), record.get("compound_label")] if isinstance(value, str)],
            "source_occurrences": [{"structure_id": structure_id, "segment_id": spec.get("segment_id"), "compound_label": spec.get("compound_label"), "figure_object_id": None}],
            "evidence_refs": _unique([*spec.get("evidence_refs", []), *record.get("evidence_refs", [])]) or [f"placeholder:{structure_id}"],
            "node_status": "STEREO_UNRESOLVED" if stereo_only else "PLACEHOLDER_UNRESOLVED",
            "release_to_export": False,
        }

    def _textual_agent(self, *, kind: str, label: str, event: dict[str, Any], compound_nodes: list[dict[str, Any]]) -> str:
        node_id = f"agent:{kind.casefold()}:{_safe(label.casefold())}"
        if any(item["node_id"] == node_id for item in compound_nodes):
            return node_id
        compound_nodes.append(
            {
                "node_id": node_id, "structure_id": node_id, "segment_id": None, "compound_label": label,
                "canonical_smiles_isomeric": None, "canonical_smiles_connectivity": None, "inchi": None, "inchikey": None, "molecular_formula": None,
                "formal_charge": None, "component_type": "TEXTUAL_ROLE_ONLY", "connectivity_status": "NOT_EVALUATED", "stereo_status": "STEREO_NOT_APPLICABLE",
                "visual_review_status": "NOT_APPLICABLE", "symbol_status": "NOT_APPLICABLE", "aliases": [label],
                "source_occurrences": [{"structure_id": node_id, "segment_id": None, "compound_label": label, "figure_object_id": None}],
                "evidence_refs": _unique(list(event.get("evidence_refs", []))) or [f"text-agent:{node_id}"], "node_status": "TEXTUAL_ROLE_ONLY", "release_to_export": False,
            }
        )
        return node_id

    def _build_reaction(
        self,
        *,
        validated_reaction: dict[str, Any],
        records: dict[str, dict[str, Any]],
        topology: dict[str, Any] | None,
        condition_regions: dict[str, dict[str, Any]],
        mappings_by_object: dict[str, list[dict[str, Any]]],
        provisional: dict[str, Any] | None,
        events_by_id: dict[str, dict[str, Any]],
        node_by_structure_id: dict[str, str],
        formal_node_by_label: dict[str, set[str]],
        compound_nodes: list[dict[str, Any]],
        placeholders_by_structure: dict[str, str],
    ) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        reaction_id = str(validated_reaction["reaction_id"])
        event = events_by_id.get(str(provisional.get("text_event_id"))) if isinstance(provisional, dict) and isinstance(provisional.get("text_event_id"), str) else None
        binding = bind_reaction_participants(
            validated_reaction=validated_reaction,
            topology=topology,
            mappings_by_object=mappings_by_object,
            formal_records_by_structure_id=records,
            node_by_structure_id=node_by_structure_id,
            semantic_scene=provisional if isinstance(provisional, dict) and provisional.get("scene_kind") == "SEMANTIC_SCENE" else None,
        )
        local_nodes: list[dict[str, Any]] = []
        participants = list(binding.participants)
        for spec in binding.placeholder_specs:
            node = self._placeholder(spec, records, placeholders_by_structure)
            if node is not None:
                local_nodes.append(node)
            node_id = placeholders_by_structure[str(spec["structure_id"])]
            status = "PARTICIPANT_ROLE_CONFLICT" if "ROLE_CONFLICT" in str(spec.get("reason")) else "PARTICIPANT_MISSING" if "MISSING" in str(spec.get("reason")) else "PARTICIPANT_BINDING_AMBIGUOUS"
            participants.append({"node_id": node_id, "role": str(spec.get("role") or "UNKNOWN"), "coefficient": None, "mapping_source": "placeholder_from_topology_mapping_validation_gate", "evidence_refs": _unique(spec.get("evidence_refs", [])), "binding_status": status})
        topology_for_conditions = None
        if topology is not None:
            topology_for_conditions = {"condition_regions": [condition_regions[item] for item in topology.get("condition_region_ids", []) if item in condition_regions]}
        conditions, results, condition_evidence = build_condition_bundle(event, topology_for_conditions)
        relations: list[dict[str, Any]] = []
        agent_map = (
            ("metal", "CATALYZES", "catalyst_node_ids", "CATALYST", "METAL"),
            ("catalysts", "CATALYZES", "catalyst_node_ids", "CATALYST", "CATALYST"),
            ("ligand", "USES_LIGAND", "ligand_node_ids", "LIGAND", "LIGAND"),
            ("solvents", "USES_SOLVENT", "solvent_node_ids", "SOLVENT", "SOLVENT"),
            ("additives", "USES_ADDITIVE", "additive_node_ids", "ADDITIVE", "ADDITIVE"),
            ("gases", "USES_REAGENT", "reagent_node_ids", "REAGENT", "REAGENT"),
        )
        if event is not None:
            for event_key, relation_type, condition_key, role, agent_kind in agent_map:
                for label in event.get(event_key, []):
                    if not isinstance(label, str) or not label:
                        continue
                    matching_formal_nodes = formal_node_by_label.get(label.casefold(), set())
                    node_id = next(iter(matching_formal_nodes)) if len(matching_formal_nodes) == 1 else self._textual_agent(kind=agent_kind, label=label, event=event, compound_nodes=compound_nodes)
                    conditions[condition_key].append(node_id)
                    participant = {"node_id": node_id, "role": role, "coefficient": None, "mapping_source": "chemical_semantics", "evidence_refs": _unique(event.get("evidence_refs", [])), "binding_status": "PARTICIPANT_BINDING_CONFIRMED"}
                    participants.append(participant)
                    relations.append(self._relation(node_id, reaction_id, relation_type, participant["evidence_refs"], "TEXT_ROLE_CONFIRMED"))
        scope = self._scope(event, provisional)
        blockers: list[str] = []
        if validated_reaction.get("release_to_graph") is not True:
            blockers.append("REACTION_VALIDATION_NOT_RELEASED")
        if any(status != "PARTICIPANT_BINDING_CONFIRMED" for status in binding.statuses):
            blockers.extend(binding.statuses)
        reactants = [item for item in participants if item["role"] == "REACTANT"]
        products = [item for item in participants if item["role"] == "PRODUCT"]
        formal_ids = {item["node_id"] for item in compound_nodes if item.get("node_status") == "FORMAL_RELEASED" and item.get("release_to_export") is True}
        if not reactants or not products or any(item["node_id"] not in formal_ids for item in reactants + products):
            blockers.append("PARTICIPANT_MISSING")
        if conditions["conflicts"]:
            blockers.append("CONDITION_CONFLICT")
        if scope in {"MECHANISTIC", "CATALYTIC_CYCLE"}:
            blockers.append("NON_EXPORTABLE_REACTION_SCOPE")
        evidence = _unique([*validated_reaction.get("evidence_refs", []), *binding.evidence_refs, *condition_evidence, *(event.get("evidence_refs", []) if event else [])])
        if not evidence:
            blockers.append("PROVENANCE_INCOMPLETE")
        if event is None:
            blockers.append("TEXT_EVENT_UNRESOLVED")
        for participant in participants:
            if participant["role"] == "REACTANT":
                relations.append(self._relation(participant["node_id"], reaction_id, "REACTANT_IN", participant["evidence_refs"], participant["binding_status"]))
            elif participant["role"] == "PRODUCT":
                relations.append(self._relation(reaction_id, participant["node_id"], "PRODUCES", participant["evidence_refs"], participant["binding_status"]))
        blockers = sorted(set(blockers))
        export_status = "READY_FOR_EXPORT" if not blockers else "BLOCKED_FROM_EXPORT"
        validation_status = "REACTION_VALID" if validated_reaction.get("structure_consistency_status") == "REACTION_STRUCTURE_VALID" else "REACTION_REVIEW_REQUIRED"
        reaction = {
            "reaction_id": reaction_id,
            "source_reaction_ids": [reaction_id],
            "reaction_scope": scope,
            "reaction_type": event.get("reaction_type") if event is not None and isinstance(event.get("reaction_type"), str) else validated_reaction.get("reaction_type") if isinstance(validated_reaction.get("reaction_type"), str) else None,
            "participants": participants,
            "conditions": conditions,
            "results": results,
            "reaction_type_compatibility": str(validated_reaction.get("reaction_type_compatibility") or "REACTION_TYPE_NOT_AVAILABLE"),
            "structure_consistency_status": str(validated_reaction.get("structure_consistency_status") or "REACTION_REVIEW_REQUIRED"),
            "source_event_ids": [str(event["event_id"])] if event is not None else [],
            "figure_ids": [
                value
                for value in [
                    str(topology["figure_id"])
                    if topology is not None and isinstance(topology.get("figure_id"), str)
                    else str(provisional["figure_id"])
                    if isinstance(provisional, dict) and isinstance(provisional.get("figure_id"), str)
                    else None
                ]
                if value
            ],
            "evidence_refs": evidence or [f"reaction:{reaction_id}"],
            "validation_status": validation_status,
            "export_status": export_status,
            "blocking_statuses": blockers,
            "aho_fields": dict(validated_reaction.get("aho_fields", {})) if isinstance(validated_reaction.get("aho_fields"), dict) else {},
        }
        queue = [self._queue("REACTION", reaction_id, blockers, [item["node_id"] for item in participants], [reaction_id], reaction["evidence_refs"], "Resolve upstream topology/mapping/structure/condition evidence before export.")] if blockers else []
        return reaction, relations, queue, local_nodes

    @staticmethod
    def _document_doi(document_layout: dict[str, Any]) -> dict[str, Any] | None:
        """Return one DOI only when the normalized paper text states it uniquely.

        References are deliberately ignored unless their block is a document
        citation/DOI locator.  Multiple distinct candidates remain unresolved;
        a graph must never select one by position or frequency.
        """
        candidates: dict[str, list[str]] = defaultdict(list)
        for page in document_layout.get("pages", []):
            if not isinstance(page, dict):
                continue
            for collection_name in ("text_blocks", "captions"):
                for block in page.get(collection_name, []):
                    if not isinstance(block, dict):
                        continue
                    content = block.get("content")
                    if not isinstance(content, str):
                        continue
                    locator = content.casefold()
                    if not any(marker in locator for marker in ("doi.org/", "doi:", "how to cite")):
                        continue
                    block_id = block.get("block_id")
                    if not isinstance(block_id, str) or not block_id:
                        continue
                    for match in _DOI_PATTERN.findall(content):
                        doi = match.rstrip(".,;:)]}")
                        candidates[doi.casefold()].append(block_id)
        if len(candidates) != 1:
            return None
        doi_key, block_ids = next(iter(candidates.items()))
        return {
            "value": doi_key,
            "evidence_refs": [f"document-layout:{block_id}:doi" for block_id in sorted(set(block_ids))],
            "source_type": "DOCUMENT_LAYOUT_TEXT",
            "confidence": None,
        }

    @staticmethod
    def _scope_instance_rows(
        source: dict[str, Any],
        *,
        document_doi: dict[str, Any] | None = None,
        entity_registry: EntityRegistry | None = None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        """Project only formally released v2 Scope instances into the graph."""
        nodes: list[dict[str, Any]] = []
        reactions: list[dict[str, Any]] = []
        relations: list[dict[str, Any]] = []
        queue: list[dict[str, Any]] = []
        textual_condition_nodes: dict[str, dict[str, Any]] = {}
        external_condition_nodes: dict[str, dict[str, Any]] = {}

        def materialize_textual_condition(*, kind: str, name: str, evidence_refs: list[str]) -> str:
            """Retain named v2 condition evidence without inventing a structure.

            Names are graph-connected so that downstream users can distinguish
            absent text from an unapproved structure.  They remain
            ``TEXTUAL_ROLE_ONLY`` and can never supply a SMILES field.
            """
            node_id = f"agent:{kind.casefold()}:{_safe(name.casefold())}"
            existing = textual_condition_nodes.get(node_id)
            if existing is None:
                textual_condition_nodes[node_id] = {
                    "node_id": node_id,
                    "structure_id": node_id,
                    "segment_id": None,
                    "compound_label": name,
                    "canonical_smiles_isomeric": None,
                    "canonical_smiles_connectivity": None,
                    "inchi": None,
                    "inchikey": None,
                    "molecular_formula": None,
                    "formal_charge": None,
                    "component_type": "TEXTUAL_ROLE_ONLY",
                    "connectivity_status": "NOT_EVALUATED",
                    "stereo_status": "NOT_APPLICABLE",
                    "visual_review_status": "NOT_APPLICABLE",
                    "symbol_status": "NOT_APPLICABLE",
                    "aliases": [name],
                    "source_occurrences": [],
                    "evidence_refs": _unique(evidence_refs) or [f"v2-condition:{kind}:{name}"],
                    "node_status": "TEXTUAL_ROLE_ONLY",
                    "release_to_export": False,
                }
            else:
                existing["evidence_refs"] = _unique([*existing["evidence_refs"], *evidence_refs])
            return node_id

        def materialize_condition(
            *,
            kind: str,
            name: str,
            evidence_refs: list[str],
            entity_type: str | None,
        ) -> tuple[str, list[str], str]:
            """Use a structure only when its DOI binding is exact and signed.

            This function deliberately has no name-to-SMILES fallback.  The
            registry may enrich an already explicit condition name, but an
            absent/ambiguous DOI binding continues through the text-only
            branch with the original evidence intact.
            """
            doi = document_doi.get("value") if isinstance(document_doi, dict) else None
            if entity_registry is not None and entity_type is not None and isinstance(doi, str) and doi:
                resolved = entity_registry.resolve(name, doi, entity_type=entity_type)
                binding_refs = _unique(resolved.get("binding_evidence_refs", []))
                has_binding_evidence = bool(set(evidence_refs) & set(binding_refs))
                if resolved.get("status") == "DOI_ENTITY_VERIFIED" and has_binding_evidence:
                    entity_id = str(resolved["entity_id"])
                    signature = str(resolved["structure_signature_sha256"])
                    smiles = str(resolved["canonical_smiles"])
                    binding_id = str(resolved["binding_id"])
                    node_id = f"external-agent:{kind.casefold()}:{_safe(entity_id)}:{signature[:16]}"
                    node_refs = _unique([
                        *evidence_refs,
                        *_unique(resolved.get("evidence_refs", [])),
                        f"doi-entity-binding:{binding_id}",
                    ])
                    existing = external_condition_nodes.get(node_id)
                    if existing is None:
                        observed_name = resolved.get("binding_observed_name")
                        stereo_status = (
                            "STEREO_TEXT_CONFIRMED"
                            if kind == "LIGAND" and isinstance(observed_name, str) and observed_name.startswith(("(R)-", "(S)-"))
                            else "STEREO_NOT_APPLICABLE"
                        )
                        external_condition_nodes[node_id] = {
                            "node_id": node_id,
                            "structure_id": f"external-registry:{entity_id}:{signature[:16]}",
                            "segment_id": None,
                            "compound_label": name,
                            "canonical_smiles_isomeric": smiles,
                            "canonical_smiles_connectivity": smiles,
                            "inchi": None,
                            "inchikey": resolved.get("inchikey"),
                            "molecular_formula": None,
                            "formal_charge": None,
                            "component_type": "MULTI_COMPONENT" if "." in smiles else "SINGLE_COMPONENT",
                            "connectivity_status": "EXTERNAL_REFERENCE_VALIDATED",
                            "stereo_status": stereo_status,
                            "visual_review_status": "NOT_APPLICABLE",
                            "symbol_status": "NOT_APPLICABLE",
                            "aliases": _unique([name, observed_name]),
                            "source_occurrences": [],
                            "evidence_refs": node_refs,
                            "node_status": "FORMAL_RELEASED",
                            "release_to_export": True,
                        }
                    else:
                        existing["aliases"] = _unique([*existing["aliases"], name])
                        existing["evidence_refs"] = _unique([*existing["evidence_refs"], *node_refs])
                    return node_id, node_refs, "DOI_ENTITY_VERIFIED"
            return materialize_textual_condition(kind=kind, name=name, evidence_refs=evidence_refs), evidence_refs, "TEXTUAL_CONDITION_EVIDENCED"

        for row in source.get("reaction_instances", []):
            if not isinstance(row, dict):
                continue
            reaction_id = str(row.get("reaction_instance_id") or "unknown")
            refs = _unique(row.get("provenance", [])) or [f"scope-instance-v2:{reaction_id}"]
            formal = row.get("instance_status") == "FORMAL_REACTION_READY" and row.get("release_to_graph") is True and row.get("release_to_csv") is True
            if not formal:
                queue.append(ReactionGraphBuilder._queue("SCOPE_REACTION_INSTANCE_V2", reaction_id, _unique(row.get("blocking_reasons", [])) or [str(row.get("instance_status") or "INSTANCE_NOT_FORMAL")], [], [], refs, "Only FORMAL_REACTION_READY v2 instances with both release flags may enter the formal graph."))
                continue
            reactant = row.get("reactant_participant") if isinstance(row.get("reactant_participant"), dict) else {}
            product = row.get("product_participant") if isinstance(row.get("product_participant"), dict) else {}
            reactant_smiles, product_smiles = reactant.get("canonical_smiles"), product.get("canonical_smiles")
            if not isinstance(reactant_smiles, str) or not reactant_smiles or not isinstance(product_smiles, str) or not product_smiles:
                queue.append(ReactionGraphBuilder._queue("SCOPE_REACTION_INSTANCE_V2", reaction_id, ["FORMAL_PARTICIPANT_STRUCTURE_MISSING"], [], [], refs, "Return the missing formal participant through the v2 validator."))
                continue
            reactant_id = f"scope-v2-node:{reactant.get('participant_id')}"
            product_id = f"scope-v2-node:{product.get('participant_id')}"
            def node(node_id: str, participant: dict[str, Any], smiles: str) -> dict[str, Any]:
                label = participant.get("label") if isinstance(participant.get("label"), str) else None
                return {"node_id": node_id, "structure_id": str(participant.get("structure_object_id") or node_id), "segment_id": None, "compound_label": label, "canonical_smiles_isomeric": smiles, "canonical_smiles_connectivity": smiles, "inchi": None, "inchikey": None, "molecular_formula": None, "formal_charge": None, "component_type": "SINGLE_COMPONENT", "connectivity_status": "CONNECTIVITY_VALID", "stereo_status": "STEREO_CONFIRMED", "visual_review_status": "VISUAL_REVIEW_PASS", "symbol_status": "NOT_APPLICABLE", "aliases": [label] if label else [], "source_occurrences": [], "evidence_refs": refs, "node_status": "FORMAL_RELEASED", "release_to_export": True}
            nodes.extend([node(reactant_id, reactant, reactant_smiles), node(product_id, product, product_smiles)])
            # Footnote overrides are an explicit upstream v2 condition layer,
            # not an inference opportunity.  Later declared layers take
            # precedence over shared-template fields.
            fields = {
                name: value
                for layer in [*row.get("condition_layers", []), *row.get("footnote_overrides", [])]
                if isinstance(layer, dict)
                for name, value in (layer.get("fields", {}) or {}).items()
                if isinstance(value, dict)
            }
            conditions_field = fields.get("conditions", {})
            condition_values = conditions_field.get("value") if isinstance(conditions_field.get("value"), dict) else {}

            def field_value(record: dict[str, Any] | None, *, fallback_value: Any = None, fallback_refs: list[str] | None = None) -> dict[str, Any]:
                record = record if isinstance(record, dict) else {}
                status = str(record.get("status") or "")
                if status == "VERIFIED":
                    source_type = "EXPLICIT"
                elif status in {"EXPLICIT", "INHERITED", "NOT_FOUND"}:
                    source_type = status
                else:
                    source_type = "NOT_FOUND" if record.get("value", fallback_value) is None else "INHERITED"
                return {
                    "value": record.get("value", fallback_value),
                    "source_type": source_type,
                    "source_event_id": None,
                    "evidence_refs": _unique(record.get("provenance_ids", [])) or fallback_refs or refs,
                    "confidence": None,
                }

            def condition_value(name: str) -> dict[str, Any]:
                direct = fields.get(name)
                if isinstance(direct, dict):
                    return field_value(direct)
                return field_value(
                    None,
                    fallback_value=condition_values.get(name),
                    fallback_refs=_unique(conditions_field.get("provenance_ids", [])) or refs,
                )

            def named_condition_values(name: str) -> tuple[list[str], list[str]]:
                record = fields.get(name)
                if not isinstance(record, dict) or str(record.get("status") or "") not in {"VERIFIED", "INHERITED", "EXPLICIT"}:
                    return [], []
                values = record.get("value")
                if not isinstance(values, list):
                    return [], []
                # Preserve only already-declared string tokens.  In
                # particular, this does not normalize names into SMILES.
                return _unique(values), _unique(record.get("provenance_ids", [])) or refs

            condition_bundle = {
                "temperature_c": condition_value("temperature_c"),
                "pressure_atm": condition_value("pressure_atm"),
                "time_h": condition_value("time_h"),
                "substrate_catalyst_ratio": condition_value("substrate_catalyst_ratio"),
                "solvent_node_ids": [], "additive_node_ids": [], "catalyst_node_ids": [], "ligand_node_ids": [], "reagent_node_ids": [], "other_conditions": [], "conflicts": [],
            }
            condition_relations: list[dict[str, Any]] = []
            condition_refs: list[str] = []
            for field_name, relation_type, condition_key, kind, entity_type in (
                ("metal", "CATALYZES", "catalyst_node_ids", "METAL", None),
                ("catalysts", "CATALYZES", "catalyst_node_ids", "CATALYST", "CATALYST"),
                ("ligand", "USES_LIGAND", "ligand_node_ids", "LIGAND", "LIGAND"),
                ("solvents", "USES_SOLVENT", "solvent_node_ids", "SOLVENT", "SOLVENT"),
                ("additives", "USES_ADDITIVE", "additive_node_ids", "ADDITIVE", "ADDITIVE"),
                ("gases", "USES_REAGENT", "reagent_node_ids", "GAS", None),
            ):
                values, field_refs = named_condition_values(field_name)
                for value in values:
                    node_id, relation_refs, relation_status = materialize_condition(
                        kind=kind,
                        name=value,
                        evidence_refs=field_refs,
                        entity_type=entity_type,
                    )
                    condition_bundle[condition_key].append(node_id)
                    condition_relations.append(ReactionGraphBuilder._relation(node_id, reaction_id, relation_type, relation_refs, relation_status))
                if values:
                    condition_refs.extend(field_refs)
                    if field_name == "gases":
                        condition_bundle["other_conditions"].append({"condition_kind": "GAS", "values": values, "evidence_refs": field_refs, "status": "TEXTUAL_CONDITION_EVIDENCED"})
            mol_percent = condition_values.get("mol_percent")
            if isinstance(mol_percent, list) and mol_percent:
                condition_bundle["other_conditions"].append({"condition_kind": "MOL_PERCENT", "values": mol_percent, "evidence_refs": _unique(conditions_field.get("provenance_ids", [])) or refs, "status": "TEXTUAL_CONDITION_EVIDENCED"})

            result_fields = row.get("result_fields") if isinstance(row.get("result_fields"), dict) else {}
            reaction = {
                "reaction_id": reaction_id,
                "source_reaction_ids": [reaction_id],
                "reaction_scope": "SUBSTRATE_SCOPE",
                "reaction_type": "scope_template_transformation",
                "participants": [
                    {"node_id": reactant_id, "role": "REACTANT", "coefficient": None, "mapping_source": "scope_reaction_instance_v2", "evidence_refs": refs, "binding_status": "PARTICIPANT_BINDING_CONFIRMED"},
                    {"node_id": product_id, "role": "PRODUCT", "coefficient": None, "mapping_source": "scope_reaction_instance_v2", "evidence_refs": refs, "binding_status": "PARTICIPANT_BINDING_CONFIRMED"},
                ],
                "conditions": condition_bundle,
                "results": {
                    "yield_percent": field_value(result_fields.get("yield")),
                    "ee_percent": field_value(result_fields.get("ee")),
                    "dr": field_value(result_fields.get("dr")),
                    "ddg": field_value(result_fields.get("ddg")),
                },
                "reaction_type_compatibility": "REACTION_TYPE_COMPATIBLE",
                "structure_consistency_status": "REACTION_STRUCTURE_VALID",
                "source_event_ids": [],
                "figure_ids": [str(row.get("figure_id"))],
                "evidence_refs": _unique([*refs, *condition_refs]),
                "validation_status": "REACTION_VALID",
                "export_status": "READY_FOR_EXPORT",
                "blocking_statuses": [],
                "aho_fields": {"doi": document_doi} if document_doi is not None else {},
            }
            reactions.append(reaction)
            relations.extend([ReactionGraphBuilder._relation(reactant_id, reaction_id, "REACTANT_IN", refs, "PARTICIPANT_BINDING_CONFIRMED"), ReactionGraphBuilder._relation(reaction_id, product_id, "PRODUCES", refs, "PARTICIPANT_BINDING_CONFIRMED"), *condition_relations])
        nodes.extend(textual_condition_nodes.values())
        nodes.extend(external_condition_nodes.values())
        return nodes, reactions, relations, queue

    @staticmethod
    def _scope(event: dict[str, Any] | None, provisional: dict[str, Any] | None) -> str:
        for item in (event, provisional):
            if not isinstance(item, dict):
                continue
            value = item.get("reaction_scope") or item.get("scope")
            if isinstance(value, str) and value in _SCOPE_VALUES:
                return value
        # A unique text-to-topology mapping plus a validated reaction is an
        # explicit programmatic target-reaction record, not a chemistry guess.
        if isinstance(provisional, dict) and provisional.get("status") == "MULTIMODAL_CONFIRMED":
            return "TARGET_REACTION"
        return "UNKNOWN"

    @staticmethod
    def _relation(source_id: str, target_id: str, relation_type: str, evidence_refs: list[str], status: str) -> dict[str, Any]:
        return {"relation_id": f"{relation_type.casefold()}:{source_id}:{target_id}", "source_id": source_id, "target_id": target_id, "relation_type": relation_type, "evidence_refs": _unique(evidence_refs) or [f"relation:{relation_type}:{source_id}:{target_id}"], "status": status}

    @staticmethod
    def _queue(object_type: str, object_id: str, statuses: list[str], node_ids: list[str], reaction_ids: list[str], evidence_refs: list[str], action: str) -> dict[str, Any]:
        return {"object_type": object_type, "object_id": object_id, "blocking_statuses": sorted(set(statuses)) or ["REVIEW_REQUIRED"], "related_node_ids": sorted(set(node_ids)), "related_reaction_ids": sorted(set(reaction_ids)), "evidence_refs": _unique(evidence_refs), "recommended_action": action, "release_blocked": True}

    @staticmethod
    def _dedupe_queue(queue: list[dict[str, Any]]) -> None:
        unique: dict[str, dict[str, Any]] = {}
        for item in queue:
            key = sha256_value({key: item.get(key) for key in ("object_type", "object_id", "blocking_statuses", "related_node_ids", "related_reaction_ids")})
            if key not in unique:
                unique[key] = item
        queue[:] = list(unique.values())

    @staticmethod
    def _merge_duplicate_events(reactions: list[dict[str, Any]], relations: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
        grouped: dict[tuple[Any, ...], list[dict[str, Any]]] = defaultdict(list)
        for reaction in reactions:
            participants = reaction["participants"]
            reactants = tuple(sorted(item["node_id"] for item in participants if item["role"] == "REACTANT"))
            products = tuple(sorted(item["node_id"] for item in participants if item["role"] == "PRODUCT"))
            conditions = reaction["conditions"]
            key = (
                reactants, products, reaction["reaction_scope"],
                conditions["temperature_c"]["value"], conditions["pressure_atm"]["value"], conditions["time_h"]["value"],
                tuple(reaction["source_event_ids"]) or (reaction["reaction_id"],),
            )
            grouped[key].append(reaction)
        output: list[dict[str, Any]] = []
        remap: dict[str, str] = {}
        merges = 0
        for members in grouped.values():
            primary = sorted(members, key=lambda item: item["reaction_id"])[0]
            for duplicate in members:
                remap[duplicate["reaction_id"]] = primary["reaction_id"]
            if len(members) > 1 and primary["source_event_ids"]:
                merges += len(members) - 1
                primary["source_reaction_ids"] = sorted({source for item in members for source in item["source_reaction_ids"]})
                primary["figure_ids"] = sorted({figure for item in members for figure in item["figure_ids"]})
                primary["evidence_refs"] = _unique([reference for item in members for reference in item["evidence_refs"]])
            output.append(primary)
        output_ids = {item["reaction_id"] for item in output}
        new_relations = []
        for relation in relations:
            source_id = remap.get(relation["source_id"], relation["source_id"])
            target_id = remap.get(relation["target_id"], relation["target_id"])
            relation = {**relation, "source_id": source_id, "target_id": target_id, "relation_id": f"{relation['relation_type'].casefold()}:{source_id}:{target_id}"}
            if relation["source_id"] in output_ids or relation["target_id"] in output_ids or relation["relation_type"] not in {"REACTANT_IN", "PRODUCES"}:
                new_relations.append(relation)
        deduped = {sha256_value(item): item for item in new_relations}
        return sorted(output, key=lambda item: item["reaction_id"]), list(deduped.values()), merges

    @staticmethod
    def _input_provenance(paths: dict[str, Path]) -> list[dict[str, Any]]:
        return [
            {"evidence_id": f"graph-input-{name}-{sha256_file(path)[:16]}", "producer": "reaction_graph_builder", "source_type": "PUBLIC_JSON_INPUT", "source_ref": str(path), "source_hash": sha256_file(path), "page": None, "bbox": None, "field_paths": ["data"], "notes": None}
            for name, path in paths.items()
        ]

    @staticmethod
    def _legacy_projection(compound_nodes: list[dict[str, Any]], reaction_nodes: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        nodes = [
            {"node_id": node["node_id"], "label": node["compound_label"], "structure": {"value": node["canonical_smiles_isomeric"], "status": "VERIFIED" if node["node_status"] == "FORMAL_RELEASED" else "UNRESOLVED", "provenance_ids": node["evidence_refs"], "reason": None if node["node_status"] == "FORMAL_RELEASED" else node["node_status"]}, "provenance_ids": node["evidence_refs"]}
            for node in compound_nodes
        ]
        edges = []
        for reaction in reaction_nodes:
            reactants = [item["node_id"] for item in reaction["participants"] if item["role"] == "REACTANT"]
            products = [item["node_id"] for item in reaction["participants"] if item["role"] == "PRODUCT"]
            edges.append({"reaction_id": reaction["reaction_id"], "reactant_node_ids": reactants, "product_node_ids": products, "doi": {"value": None, "status": "NOT_EVALUATED", "provenance_ids": reaction["evidence_refs"], "reason": "DOI_NOT_IN_GRAPH_INPUT"}, "conditions": {}, "validation": {"value": reaction["validation_status"], "status": "VERIFIED" if reaction["export_status"] == "READY_FOR_EXPORT" else "UNRESOLVED", "provenance_ids": reaction["evidence_refs"], "reason": None if reaction["export_status"] == "READY_FOR_EXPORT" else "REACTION_BLOCKED_FROM_EXPORT"}, "provenance_ids": reaction["evidence_refs"]})
        return nodes, edges

    @staticmethod
    def _report(*, document_id: str, graph_id: str, compound_nodes: list[dict[str, Any]], reaction_nodes: list[dict[str, Any]], routes: list[dict[str, Any]], review_queue: list[dict[str, Any]], identity_merge_count: int, duplicate_event_merge_count: int, graph_status: str) -> dict[str, Any]:
        blocking = Counter(status for item in review_queue for status in item.get("blocking_statuses", []))
        return {
            "document_id": document_id,
            "graph_id": graph_id,
            "graph_builder_version": GRAPH_BUILDER_VERSION,
            "graph_status": graph_status,
            "counts": {
                "formal_compound_node_count": sum(item["node_status"] == "FORMAL_RELEASED" for item in compound_nodes),
                "placeholder_node_count": sum(item["node_status"] in {"PLACEHOLDER_UNRESOLVED", "STEREO_UNRESOLVED"} for item in compound_nodes),
                "reaction_event_count": len(reaction_nodes),
                "ready_for_export_count": sum(item["export_status"] == "READY_FOR_EXPORT" for item in reaction_nodes),
                "blocked_from_export_count": sum(item["export_status"] == "BLOCKED_FROM_EXPORT" for item in reaction_nodes),
                "route_count": len(routes),
                "identity_merge_count": identity_merge_count,
                "duplicate_event_merge_count": duplicate_event_merge_count,
                "identity_conflict_count": blocking["NODE_IDENTITY_CONFLICT"],
                "participant_binding_conflict_count": sum(value for key, value in blocking.items() if key.startswith("PARTICIPANT_")),
                "condition_conflict_count": blocking["CONDITION_CONFLICT"],
                "provenance_incomplete_count": blocking["PROVENANCE_INCOMPLETE"],
                "review_queue_count": len(review_queue),
            },
            "ready_reaction_ids": [item["reaction_id"] for item in reaction_nodes if item["export_status"] == "READY_FOR_EXPORT"],
            "blocked_reaction_ids": [item["reaction_id"] for item in reaction_nodes if item["export_status"] != "READY_FOR_EXPORT"],
            "blocking_status_counts": dict(sorted(blocking.items())),
        }
