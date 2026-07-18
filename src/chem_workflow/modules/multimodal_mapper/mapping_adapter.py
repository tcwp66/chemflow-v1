"""Deterministic, evidence-bound text/figure reaction mapping."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from chem_workflow.interfaces.base_module import ModuleExecution
from chem_workflow.io import atomic_write_json, load_json, sha256_file, sha256_value
from chem_workflow.modules.multimodal_mapper.contract import MultimodalMapperModule
from chem_workflow.statuses.common import ModuleStatus


@dataclass(frozen=True)
class MultimodalMappingSettings:
    chemical_semantics_path: Path | None = None
    reaction_topology_path: Path | None = None


def _artifact_data(path: Path, expected_schema: str) -> dict[str, Any]:
    value = load_json(path)
    if isinstance(value, dict) and value.get("schema_name") == expected_schema:
        value = value.get("data")
    if not isinstance(value, dict):
        raise ValueError(f"{path.name} must contain a JSON data object.")
    return value


def _reference_key(value: str) -> str:
    return "".join(value.casefold().replace("fig.", "figure").split())


class ReactionMultimodalMapper(MultimodalMapperModule):
    """Bind text labels to only explicitly observed local figure labels.

    This mapper intentionally has no structure-image classifier and no chemical
    knowledge fallback.  If a local number cannot be uniquely bound to a visual
    object, the object remains useful topology evidence but is labelled
    ``LABEL_UNRESOLVED``.
    """

    mapper_version = "reaction-multimodal-mapper-1.0.0"

    def __init__(self, settings: MultimodalMappingSettings | None = None) -> None:
        self.settings = settings or MultimodalMappingSettings()

    def _resolve_inputs(self, inputs: dict[str, dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any], str | None, str | None]:
        if self.settings.chemical_semantics_path is not None:
            semantic_path = self.settings.chemical_semantics_path.resolve()
            if not semantic_path.is_file():
                raise FileNotFoundError(f"chemical_semantics.json does not exist: {semantic_path}")
            semantics = _artifact_data(semantic_path, "chem_workflow.chemical_semantics")
            semantic_ref = str(semantic_path)
        else:
            artifact = inputs.get("semantic_parser")
            if not artifact or not isinstance(artifact.get("data"), dict):
                raise ValueError("Multimodal mapper requires chemical_semantics.json or semantic_parser artifact.")
            semantics = artifact["data"]
            semantic_ref = semantics.get("semantic_output_path") if isinstance(semantics.get("semantic_output_path"), str) else None
        if self.settings.reaction_topology_path is not None:
            topology_path = self.settings.reaction_topology_path.resolve()
            if not topology_path.is_file():
                raise FileNotFoundError(f"reaction_topology.json does not exist: {topology_path}")
            topology = _artifact_data(topology_path, "chem_workflow.reaction_topology")
            topology_ref = str(topology_path)
        else:
            artifact = inputs.get("topology_parser")
            if not artifact or not isinstance(artifact.get("data"), dict):
                raise ValueError("Multimodal mapper requires reaction_topology.json or topology_parser artifact.")
            topology = artifact["data"]
            topology_ref = topology.get("topology_output_path") if isinstance(topology.get("topology_output_path"), str) else None
        return semantics, topology, semantic_ref, topology_ref

    @staticmethod
    def _validate(semantics: dict[str, Any], topology: dict[str, Any]) -> None:
        if not isinstance(semantics.get("document_id"), str):
            raise ValueError("chemical_semantics.json is missing document_id.")
        if semantics.get("document_id") != topology.get("document_id"):
            raise ValueError("chemical_semantics.json and reaction_topology.json have different document_id values.")
        for key in ("reaction_events",):
            if not isinstance(semantics.get(key), list):
                raise ValueError(f"chemical_semantics.json has malformed {key}.")
        for key in ("figures", "structure_objects", "figure_reactions"):
            if not isinstance(topology.get(key), list):
                raise ValueError(f"reaction_topology.json has malformed {key}.")

    @staticmethod
    def _observed_label(structure: dict[str, Any]) -> str | None:
        if structure.get("label_status") != "LABEL_RESOLVED":
            return None
        values = {str(item.get("label")) for item in structure.get("label_candidates", []) if isinstance(item, dict) and isinstance(item.get("label"), str)}
        return next(iter(values)) if len(values) == 1 else None

    def _candidate_events(self, *, figure: dict[str, Any], events: list[dict[str, Any]]) -> list[dict[str, Any]]:
        refs = {_reference_key(value) for value in figure.get("figure_refs", []) if isinstance(value, str)}
        if not refs:
            return []
        return [
            event
            for event in events
            if isinstance(event, dict)
            and any(_reference_key(ref) in refs for ref in event.get("figure_refs", []) if isinstance(ref, str))
        ]

    @staticmethod
    def _event_matches_labels(event: dict[str, Any], reactant_labels: list[str | None], product_labels: list[str | None]) -> bool:
        expected_reactants = list(event.get("reactant_labels", []))
        expected_products = list(event.get("product_labels", []))
        return (
            all(label is not None for label in reactant_labels + product_labels)
            and sorted(str(label) for label in reactant_labels) == sorted(str(label) for label in expected_reactants)
            and sorted(str(label) for label in product_labels) == sorted(str(label) for label in expected_products)
        )

    def _mapping_row(
        self,
        *,
        structure: dict[str, Any],
        role: str,
        event: dict[str, Any] | None,
        status: str,
        evidence: list[str],
    ) -> dict[str, object]:
        label = self._observed_label(structure)
        if status == "MULTIMODAL_CONFIRMED":
            confidence = 0.98
        elif status == "LABEL_UNRESOLVED":
            confidence = 0.0
        elif status == "LABEL_MAPPING_CONFLICT":
            confidence = 0.0
        else:
            confidence = 0.50
        return {
            "figure_object_id": str(structure["structure_object_id"]),
            "compound_label": label,
            "reaction_role": role,
            "text_event_id": str(event["event_id"]) if event is not None else None,
            "mapping_evidence": evidence,
            "confidence": confidence,
            "status": status,
        }

    def execute(self, context, inputs: dict[str, dict[str, Any]]) -> ModuleExecution:
        semantics, topology, semantic_ref, topology_ref = self._resolve_inputs(inputs)
        self._validate(semantics, topology)
        document_id = str(semantics["document_id"])
        output_path = context.artifact_dir / self.stage_id / "multimodal_mapping.json"
        structures = {str(item["structure_object_id"]): item for item in topology["structure_objects"] if isinstance(item, dict)}
        figures = {str(item["figure_id"]): item for item in topology["figures"] if isinstance(item, dict)}
        mappings: list[dict[str, object]] = []
        provisional: list[dict[str, object]] = []
        unresolved: list[dict[str, object]] = []
        issues: list[dict[str, object]] = []
        provenance: list[dict[str, object]] = []
        events = [item for item in semantics["reaction_events"] if isinstance(item, dict)]

        for topology_reaction in topology["figure_reactions"]:
            if not isinstance(topology_reaction, dict):
                continue
            figure_id = str(topology_reaction["figure_id"])
            figure = figures.get(figure_id)
            if figure is None:
                unresolved.append({"topology_reaction_id": topology_reaction.get("reaction_id"), "status": "REVIEW_REQUIRED", "reason": "TOPOLOGY_FIGURE_MISSING"})
                continue
            reactant_objects = [structures[item] for item in topology_reaction.get("reactant_object_ids", []) if item in structures]
            product_objects = [structures[item] for item in topology_reaction.get("product_object_ids", []) if item in structures]
            local_reactants = [self._observed_label(item) for item in reactant_objects]
            local_products = [self._observed_label(item) for item in product_objects]
            candidates = self._candidate_events(figure=figure, events=events)
            exact = [event for event in candidates if self._event_matches_labels(event, local_reactants, local_products)]
            selected: dict[str, Any] | None = exact[0] if len(exact) == 1 else None

            if len(exact) > 1:
                event_status = "LABEL_MAPPING_CONFLICT"
                reason = "MULTIPLE_TEXT_EVENTS_MATCH_FIGURE_AND_LOCAL_LABELS"
            elif selected is not None and selected.get("status") == "TEXT_CONFIRMED" and topology_reaction.get("status") == "TOPOLOGY_CONFIRMED":
                event_status = "MULTIMODAL_CONFIRMED"
                reason = None
            elif any(label is None for label in local_reactants + local_products):
                event_status = "LABEL_UNRESOLVED"
                reason = "LOCAL_COMPOUND_LABEL_UNRESOLVED"
            elif len(candidates) == 1:
                selected = candidates[0]
                event_status = "LABEL_MAPPING_CONFLICT"
                reason = "LOCAL_LABELS_DO_NOT_MATCH_TEXT_EVENT"
            elif not candidates:
                event_status = "REVIEW_REQUIRED"
                reason = "NO_EXPLICIT_TEXT_FIGURE_REFERENCE"
            else:
                event_status = "LABEL_MAPPING_CONFLICT"
                reason = "MULTIPLE_TEXT_EVENTS_REFERENCE_FIGURE"

            combined_evidence = list(topology_reaction.get("evidence_refs", []))
            if selected is not None:
                combined_evidence.extend(str(item) for item in selected.get("evidence_refs", []) if isinstance(item, str))
            mapping_evidence = f"mapping-evidence-{sha256_value({'topology': topology_reaction.get('reaction_id'), 'event': selected.get('event_id') if selected else None, 'status': event_status})[:16]}"
            combined_evidence.append(mapping_evidence)
            reactant_bindings = [self._mapping_row(structure=item, role="REACTANT", event=selected, status=event_status if self._observed_label(item) is not None else "LABEL_UNRESOLVED", evidence=combined_evidence) for item in reactant_objects]
            product_bindings = [self._mapping_row(structure=item, role="PRODUCT", event=selected, status=event_status if self._observed_label(item) is not None else "LABEL_UNRESOLVED", evidence=combined_evidence) for item in product_objects]
            mappings.extend(reactant_bindings)
            mappings.extend(product_bindings)
            if event_status != "MULTIMODAL_CONFIRMED":
                unresolved.append(
                    {
                        "topology_reaction_id": topology_reaction["reaction_id"],
                        "figure_id": figure_id,
                        "text_event_id": selected.get("event_id") if selected is not None else None,
                        "status": event_status,
                        "reason": reason,
                        "evidence_refs": combined_evidence,
                    }
                )
            provisional.append(
                {
                    "provisional_reaction_id": f"mapped-{topology_reaction['reaction_id']}",
                    "text_event_id": selected.get("event_id") if selected is not None else None,
                    "topology_reaction_id": topology_reaction["reaction_id"],
                    "figure_id": figure_id,
                    "reactant_bindings": reactant_bindings,
                    "product_bindings": product_bindings,
                    "conditions": dict(selected.get("conditions", {})) if selected is not None else {},
                    "confidence": 0.98 if event_status == "MULTIMODAL_CONFIRMED" else 0.0 if event_status in {"LABEL_UNRESOLVED", "LABEL_MAPPING_CONFLICT"} else 0.50,
                    "provenance_ids": combined_evidence,
                    "status": event_status,
                }
            )
            provenance.append(
                {
                    "evidence_id": mapping_evidence,
                    "producer": self.stage_id,
                    "source_type": "TEXT_TO_FIGURE_MAPPING_RULE",
                    "source_ref": f"{semantic_ref or 'semantic_parser_artifact'}|{topology_ref or 'topology_parser_artifact'}",
                    "source_hash": sha256_value({"semantic": semantic_ref, "topology": topology_ref, "reaction": topology_reaction["reaction_id"]}),
                    "page": int(figure["page_number"]),
                    "bbox": list(figure["page_bbox"]),
                    "field_paths": ["data.mappings", "data.provisional_reactions"],
                    "notes": "Exact caption/figure-reference and local-label comparison; no structure appearance inference.",
                }
            )

        statuses = Counter(str(row["status"]) for row in provisional)
        if statuses["LABEL_MAPPING_CONFLICT"]:
            document_status, module_status = "LABEL_MAPPING_CONFLICT", ModuleStatus.REVIEW_REQUIRED
        elif provisional and not unresolved and statuses["MULTIMODAL_CONFIRMED"] == len(provisional):
            document_status, module_status = "MULTIMODAL_CONFIRMED", ModuleStatus.SUCCESS
        elif statuses["LABEL_UNRESOLVED"]:
            document_status, module_status = "LABEL_UNRESOLVED", ModuleStatus.REVIEW_REQUIRED
        elif provisional:
            document_status, module_status = "REVIEW_REQUIRED", ModuleStatus.REVIEW_REQUIRED
        else:
            document_status, module_status = "REVIEW_REQUIRED", ModuleStatus.NO_DATA
        status_summary = Counter({document_status: 1})
        status_summary.update(statuses)

        data: dict[str, object] = {
            "document_id": document_id,
            "source_semantics_path": semantic_ref,
            "source_topology_path": topology_ref,
            "mapping_output_path": str(output_path),
            "mapper_version": self.mapper_version,
            "mappings": mappings,
            "provisional_reactions": provisional,
            "unresolved_objects": unresolved,
            "status_summary": dict(sorted(status_summary.items())),
            "document_status": document_status,
        }
        context.prepare()
        atomic_write_json(output_path, data)
        return ModuleExecution(
            status=module_status,
            data=data,
            provenance=provenance,
            issues=issues,
            metrics={
                "topology_reaction_count": len(topology.get("figure_reactions", [])),
                "mapping_count": len(mappings),
                "provisional_reaction_count": len(provisional),
                "unresolved_count": len(unresolved),
            },
        )
