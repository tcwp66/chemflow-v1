"""Program-first construction of the final evidence-gated Reaction Graph."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from chem_workflow.interfaces.base_module import ModuleExecution
from chem_workflow.io import atomic_write_json, load_json, sha256_file, sha256_value
from chem_workflow.modules.reaction_graph.conditions import build_condition_bundle
from chem_workflow.modules.reaction_graph.contract import ReactionGraphModule
from chem_workflow.modules.reaction_graph.identity import build_compound_identity_registry
from chem_workflow.modules.reaction_graph.integrity import validate_graph_integrity
from chem_workflow.modules.reaction_graph.participant import bind_reaction_participants
from chem_workflow.modules.reaction_graph.routes import build_routes
from chem_workflow.statuses.common import ModuleStatus


GRAPH_BUILDER_VERSION = "reaction-graph-builder-1.0.0"
_RESOLVED_SYMBOL_STATUSES = {"RESOLVED", "RESOLVED_FROM_TEXT"}
_ALLOWED_VISUAL_STATUS = {"VISUAL_REVIEW_PASS", "VISUAL_CONNECTIVITY_MATCH"}
_SCOPE_VALUES = {"TARGET_REACTION", "SUBSTRATE_SCOPE", "OPTIMIZATION", "SYNTHETIC_STEP", "CONTROL_EXPERIMENT", "MECHANISTIC", "CATALYTIC_CYCLE", "UNKNOWN"}


@dataclass(frozen=True)
class ReactionGraphSettings:
    validated_structures_path: Path
    validated_reactions_path: Path
    visual_reviews_path: Path
    resolved_structures_path: Path
    reaction_topology_path: Path
    multimodal_mapping_path: Path
    chemical_semantics_path: Path
    symbol_definitions_path: Path | None = None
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
        if self.settings.symbol_definitions_path is not None:
            paths["symbol_definitions"] = self.settings.symbol_definitions_path.resolve()
        for name, path in paths.items():
            if not path.is_file():
                raise FileNotFoundError(f"{name} public JSON does not exist: {path}")
        context.prepare()
        artifact_dir = context.artifact_dir / self.stage_id
        cache_path = artifact_dir / "graph_build_checkpoint.json"
        fingerprint = sha256_value({"inputs": {name: sha256_file(path) for name, path in paths.items()}, "reaction_ids": self.settings.reaction_ids, "version": GRAPH_BUILDER_VERSION})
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
        output_paths = {
            "reaction_graph": artifact_dir / "reaction_graph.json",
            "graph_build_report": artifact_dir / "graph_build_report.json",
            "graph_review_queue": artifact_dir / "graph_review_queue.json",
        }
        records, preregistered_queue = self._structure_records(source)
        formal = [record for record in records.values() if record["formal_eligible"]]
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
        provisional_by_topology = {str(item["topology_reaction_id"]): item for item in source["multimodal_mapping"].get("provisional_reactions", []) if isinstance(item, dict) and isinstance(item.get("topology_reaction_id"), str)}
        events_by_id = {str(item["event_id"]): item for item in source["chemical_semantics"].get("reaction_events", []) if isinstance(item, dict) and isinstance(item.get("event_id"), str)}
        reaction_rows = [item for item in source["validated_reactions"].get("validated_reactions", source["validated_reactions"].get("reactions", [])) if isinstance(item, dict) and isinstance(item.get("reaction_id"), str)]
        if self.settings.reaction_ids:
            requested = set(self.settings.reaction_ids)
            reaction_rows = [item for item in reaction_rows if item["reaction_id"] in requested]
        reaction_candidates: list[dict[str, Any]] = []
        relations = list(identity.relations)
        for validated_reaction in sorted(reaction_rows, key=lambda item: str(item["reaction_id"])):
            reaction, local_relations, local_queue, new_placeholders = self._build_reaction(
                validated_reaction=validated_reaction,
                records=records,
                topology=topology_by_reaction.get(str(validated_reaction["reaction_id"])),
                condition_regions=topology_condition_regions,
                mappings_by_object=mappings_by_object,
                provisional=provisional_by_topology.get(str(validated_reaction["reaction_id"])),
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
        graph_provenance = self._input_provenance(paths)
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
        elif reaction_nodes:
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
            "source_paths": {name: str(path) for name, path in paths.items()},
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
            segment_id = str(validated.get("segment_id") or structure_id)
            definitions = symbols_by_segment.get(segment_id, [])
            symbol_conflict = any(str(item.get("status") or "UNRESOLVED") not in _RESOLVED_SYMBOL_STATUSES or str(item.get("role") or "") == "DUMMY_ATOM" for item in definitions)
            symbol_status = "SYMBOL_CONFLICT" if symbol_conflict else "SYMBOL_RESOLVED" if definitions else "NOT_APPLICABLE"
            messages = [item for item in validated.get("validation_messages", []) if isinstance(item, dict)]
            marker = any(item.get("code") in {"WILDCARD_ATOM_PRESENT", "UNRESOLVED_SYMBOL_DEFINITION", "RADICAL_ELECTRONS_PRESENT"} for item in messages)
            visual_status = str(visual.get("review_status")) if isinstance(visual, dict) else "VISUAL_REVIEW_INCOMPLETE"
            connectivity_ok = validated.get("release_to_graph") is True and validated.get("release_connectivity") is True and validated.get("connectivity_status") == "CONNECTIVITY_VALID"
            visual_ok = isinstance(visual, dict) and visual_status in _ALLOWED_VISUAL_STATUS and visual.get("release_to_graph") is True
            arbitration_ok = validated.get("input_gate_status") == "ACCEPTED" and bool(resolved)
            evidence = _unique([*validated.get("evidence_refs", []), *(visual.get("evidence_refs", []) if isinstance(visual, dict) else []), *resolved.get("evidence_refs", [])])
            stereo_status = str(validated.get("stereo_status") or "STEREO_NOT_EVALUATED")
            stereo_ok = stereo_status == "STEREO_NOT_APPLICABLE" or (
                stereo_status == "STEREO_VALID"
                and isinstance(visual, dict)
                and visual.get("visual_stereo_pass") is True
                and visual.get("stereo_match") is True
                and visual.get("rdkit_stereo_status") == "RDKIT_STEREO_PASS"
                and bool(visual.get("evidence_refs"))
            )
            formal = connectivity_ok and visual_ok and arbitration_ok and not symbol_conflict and not marker and stereo_ok and bool(evidence)
            record = {
                **validated,
                "structure_id": structure_id,
                "segment_id": segment_id,
                "visual_review_status": visual_status,
                "symbol_status": symbol_status,
                "source_reaction_role": resolved.get("reaction_role") if isinstance(resolved.get("reaction_role"), str) else None,
                "evidence_refs": evidence,
                "formal_eligible": formal,
                "formal_blockers": [
                    *([] if connectivity_ok else ["RDKIT_CONNECTIVITY_NOT_RELEASED"]),
                    *([] if visual_ok else ["VISUAL_REVIEW_INCOMPLETE"]),
                    *([] if arbitration_ok else ["ARBITRATION_OR_REVIEW_INCOMPLETE"]),
                    *([] if not symbol_conflict else ["SYMBOL_DEFINITION_CONFLICT"]),
                    *([] if not marker else ["MARKUSH_DUMMY_OR_RADICAL_PRESENT"]),
                    *([] if stereo_ok else ["STEREO_UNRESOLVED"]),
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
        stereo_only = "STEREO_UNRESOLVED" in record.get("formal_blockers", []) and record.get("release_connectivity") is True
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
            "stereo_status": "STEREO_UNRESOLVED" if stereo_only else str(record.get("stereo_status") or "STEREO_NOT_EVALUATED"),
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
            "figure_ids": [str(topology["figure_id"])] if topology is not None and isinstance(topology.get("figure_id"), str) else [],
            "evidence_refs": evidence or [f"reaction:{reaction_id}"],
            "validation_status": validation_status,
            "export_status": export_status,
            "blocking_statuses": blockers,
            "aho_fields": dict(validated_reaction.get("aho_fields", {})) if isinstance(validated_reaction.get("aho_fields"), dict) else {},
        }
        queue = [self._queue("REACTION", reaction_id, blockers, [item["node_id"] for item in participants], [reaction_id], reaction["evidence_refs"], "Resolve upstream topology/mapping/structure/condition evidence before export.")] if blockers else []
        return reaction, relations, queue, local_nodes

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
