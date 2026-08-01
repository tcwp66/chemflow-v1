"""Deterministic, evidence-bound text/figure reaction mapping."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path
import re
from typing import Any

from chem_workflow.interfaces.base_module import ModuleExecution
from chem_workflow.io import atomic_write_json, load_json, sha256_file, sha256_value
from chem_workflow.modules.multimodal_mapper.contract import MultimodalMapperModule
from chem_workflow.statuses.common import ModuleStatus


@dataclass(frozen=True)
class MultimodalMappingSettings:
    chemical_semantics_path: Path | None = None
    reaction_topology_path: Path | None = None
    figure_labels_path: Path | None = None


def _artifact_data(path: Path, expected_schema: str) -> dict[str, Any]:
    value = load_json(path)
    if isinstance(value, dict) and value.get("schema_name") == expected_schema:
        value = value.get("data")
    if not isinstance(value, dict):
        raise ValueError(f"{path.name} must contain a JSON data object.")
    return value


def _reference_key(value: str) -> str:
    compact = "".join(value.casefold().replace("fig.", "figure").split())
    # Captions commonly say ``Table 1`` while nearby text addresses its
    # subpanels as ``Table 1a`` / ``Table 1b``.  The shared display group is a
    # reference constraint only; the unique local-label gate below still
    # prevents cross-panel participant borrowing.
    return re.sub(r"(?<=\d)[a-z]$", "", compact)


class ReactionMultimodalMapper(MultimodalMapperModule):
    """Bind text labels to only explicitly observed local figure labels.

    This mapper intentionally has no structure-image classifier and no chemical
    knowledge fallback.  If a local number cannot be uniquely bound to a visual
    object, the object remains useful topology evidence but is labelled
    ``LABEL_UNRESOLVED``.
    """

    mapper_version = "reaction-multimodal-mapper-1.1.0"

    def __init__(self, settings: MultimodalMappingSettings | None = None) -> None:
        self.settings = settings or MultimodalMappingSettings()

    def _resolve_inputs(self, inputs: dict[str, dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any] | None, str | None, str | None, str | None]:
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
        labels: dict[str, Any] | None = None
        labels_ref: str | None = None
        if self.settings.figure_labels_path is not None:
            path = self.settings.figure_labels_path.resolve()
            if not path.is_file():
                raise FileNotFoundError(f"figure_labels.json does not exist: {path}")
            labels = _artifact_data(path, "chem_workflow.figure_labels")
            if labels.get("document_id") != semantics.get("document_id"):
                raise ValueError("figure_labels.json and chemical_semantics.json have different document_id values.")
            labels_ref = str(path)
        return semantics, topology, labels, semantic_ref, topology_ref, labels_ref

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
    def _observed_label(structure: dict[str, Any], external: dict[str, dict[str, Any]]) -> str | None:
        bound = external.get(str(structure.get("structure_object_id")))
        if bound is not None and isinstance(bound.get("label_normalized"), str):
            return str(bound["label_normalized"])
        if structure.get("label_status") != "LABEL_RESOLVED":
            return None
        values = {str(item.get("label")) for item in structure.get("label_candidates", []) if isinstance(item, dict) and isinstance(item.get("label"), str)}
        return next(iter(values)) if len(values) == 1 else None

    @staticmethod
    def _label_status(structure: dict[str, Any], external: dict[str, dict[str, Any]]) -> str:
        if ReactionMultimodalMapper._observed_label(structure, external) is not None:
            return "LABEL_PRESENT"
        status = str(structure.get("label_status") or "")
        if status in {"LABEL_NOT_PRESENT", "LABEL_NOT_APPLICABLE"}:
            return status
        if structure.get("label_candidates"):
            return "LABEL_CONFLICT" if status in {"LABEL_CONFLICT", "LABEL_MAPPING_CONFLICT"} else "LABEL_UNRESOLVED"
        return "LABEL_NOT_PRESENT"

    def _candidate_events(self, *, figure: dict[str, Any], events: list[dict[str, Any]]) -> list[dict[str, Any]]:
        refs = {_reference_key(value) for value in figure.get("figure_refs", []) if isinstance(value, str)}
        if not refs:
            return []
        return [
            event
            for event in events
            if isinstance(event, dict)
            and refs.intersection(self._event_visual_refs(event))
        ]

    @staticmethod
    def _event_visual_refs(event: dict[str, Any]) -> set[str]:
        """Return explicit Figure/Scheme and Table display references.

        A Table caption may contain the only drawn, numbered reaction template
        while the prose describes it as a Table subpanel.  These references are
        therefore equivalent *locators* for visual binding, never role or
        direction evidence.
        """

        return {
            _reference_key(value)
            for field in ("figure_refs", "table_refs")
            for value in event.get(field, [])
            if isinstance(value, str) and value
        }

    @staticmethod
    def _label_key(value: object) -> str | None:
        """Normalize an already-observed printed label for equality only."""

        if not isinstance(value, str) or not value:
            return None
        compact = "".join(value.casefold().split())
        # The descriptor remains in source-label provenance and still has to
        # pass the independent stereo gate.  For role linkage only, ``(S)-4``
        # and ``4`` denote the same printed compound identifier.
        return re.sub(r"^\([rs]\)-", "", compact)

    def _event_figure_ids(self, *, event: dict[str, Any], figures: dict[str, dict[str, Any]]) -> list[str]:
        """Return figures explicitly named by an existing semantic event.

        This is deliberately a reference comparison, not a spatial-neighbor or
        arrow-direction heuristic.  A standalone scene needs exactly one
        declared figure so that a label cannot be borrowed from another panel.
        """

        event_refs = self._event_visual_refs(event)
        if not event_refs:
            return []
        return sorted(
            figure_id
            for figure_id, figure in figures.items()
            if event_refs.intersection(
                _reference_key(value)
                for value in figure.get("figure_refs", [])
                if isinstance(value, str) and value
            )
        )

    @staticmethod
    def _external_label_index(
        *,
        figures: dict[str, dict[str, Any]],
        structures: dict[str, dict[str, Any]],
        external_labels: dict[str, dict[str, Any]],
    ) -> dict[str, dict[str, list[tuple[str, dict[str, Any]]]]]:
        """Index only unique, previously-confirmed visual label bindings."""

        indexed: dict[str, dict[str, list[tuple[str, dict[str, Any]]]]] = {}
        for object_id, binding in external_labels.items():
            structure = structures.get(object_id, {})
            figure_id = binding.get("figure_id") if isinstance(binding.get("figure_id"), str) else structure.get("figure_id")
            label = ReactionMultimodalMapper._label_key(binding.get("label_normalized"))
            if not isinstance(figure_id, str) or figure_id not in figures or label is None:
                continue
            indexed.setdefault(figure_id, {}).setdefault(label, []).append((object_id, binding))
        return indexed

    def _semantic_scene(
        self,
        *,
        event: dict[str, Any],
        figures: dict[str, dict[str, Any]],
        structures: dict[str, dict[str, Any]],
        labels_by_figure: dict[str, dict[str, list[tuple[str, dict[str, Any]]]]],
        diagnostic_rows: list[dict[str, object]],
    ) -> tuple[dict[str, object] | None, list[dict[str, object]], dict[str, object] | None]:
        """Build one template-free scene from semantic roles plus visual labels.

        The text event is the sole source of reactant/product roles.  A visual
        label binding proves only which drawn structure has that printed label.
        Topology rows are recorded below as diagnostic support and are never
        consulted to select a role.
        """

        event_id = event.get("event_id") if isinstance(event.get("event_id"), str) else None
        event_refs = [value for value in event.get("evidence_refs", []) if isinstance(value, str) and value]
        reactant_labels = [self._label_key(value) for value in event.get("reactant_labels", [])]
        product_labels = [self._label_key(value) for value in event.get("product_labels", [])]
        if (
            not event_id
            or event.get("status") != "TEXT_CONFIRMED"
            or event.get("coreference_status") == "COREFERENCE_UNRESOLVED"
            or not reactant_labels
            or not product_labels
            or any(value is None for value in [*reactant_labels, *product_labels])
            or not event_refs
        ):
            return None, [], {
                "text_event_id": event_id,
                "status": "ROLE_UNRESOLVED",
                "reason": "CONFIRMED_TEXT_REACTION_ROLES_REQUIRED_FOR_SEMANTIC_SCENE",
                "evidence_refs": event_refs,
            }
        figure_ids = self._event_figure_ids(event=event, figures=figures)
        if not figure_ids:
            return None, [], {
                "text_event_id": event_id,
                "status": "REVIEW_REQUIRED",
                "reason": "UNIQUE_EXPLICIT_FIGURE_REFERENCE_REQUIRED_FOR_SEMANTIC_SCENE",
                "evidence_refs": event_refs,
            }
        # One printed Scheme can legitimately be assembled from several MinerU
        # figure blocks.  The display reference identifies that audited group;
        # only the block that has complete, one-to-one *observed* label coverage
        # may be selected.  This is not an arrow-direction or proximity choice.
        eligible: list[tuple[str, dict[str, list[tuple[str, dict[str, Any]]]]]] = []
        diagnostics: list[dict[str, object]] = []
        for candidate_figure_id in figure_ids:
            label_index = labels_by_figure.get(candidate_figure_id, {})
            candidate_roles: dict[str, list[tuple[str, dict[str, Any]]]] = {"REACTANT": [], "PRODUCT": []}
            problem: dict[str, object] | None = None
            for role, expected_labels in (("REACTANT", reactant_labels), ("PRODUCT", product_labels)):
                for label in expected_labels:
                    matches = label_index.get(str(label), [])
                    if len(matches) != 1:
                        problem = {
                            "figure_id": candidate_figure_id,
                            "compound_label": label,
                            "status": "LABEL_MAPPING_CONFLICT" if len(matches) > 1 else "LABEL_UNRESOLVED",
                            "candidate_structure_ids": [object_id for object_id, _binding in matches],
                        }
                        break
                    candidate_roles[role].append(matches[0])
                if problem is not None:
                    break
            object_ids = [object_id for values in candidate_roles.values() for object_id, _binding in values]
            if problem is None and len(set(object_ids)) != len(object_ids):
                problem = {
                    "figure_id": candidate_figure_id,
                    "status": "LABEL_MAPPING_CONFLICT",
                    "reason": "ONE_VISUAL_STRUCTURE_CANNOT_FILL_MULTIPLE_SEMANTIC_ROLES",
                    "candidate_structure_ids": object_ids,
                }
            if problem is None:
                eligible.append((candidate_figure_id, candidate_roles))
            else:
                diagnostics.append(problem)
        if len(eligible) != 1:
            return None, [], {
                "text_event_id": event_id,
                "figure_id": eligible[0][0] if len(eligible) == 1 else None,
                "candidate_figure_ids": figure_ids,
                "eligible_figure_ids": [figure_id for figure_id, _roles in eligible],
                "status": "LABEL_MAPPING_CONFLICT" if len(eligible) > 1 else "LABEL_UNRESOLVED",
                "reason": "UNIQUE_LABEL_COVERED_FIGURE_REQUIRED_FOR_SEMANTIC_SCENE",
                "label_diagnostics": diagnostics,
                "evidence_refs": event_refs,
            }
        figure_id, role_objects = eligible[0]
        scene_id = "semantic-scene-" + sha256_value({
            "event_id": event_id,
            "figure_id": figure_id,
            "reactants": reactant_labels,
            "products": product_labels,
        })[:24]
        diagnostic_ids = [
            str(row["topology_reaction_id"])
            for row in diagnostic_rows
            if isinstance(row.get("topology_reaction_id"), str)
        ]
        visual_refs = [
            ref
            for row in diagnostic_rows
            for ref in row.get("provenance_ids", [])
            if isinstance(ref, str) and ref
        ]
        scene_refs = list(dict.fromkeys([*event_refs, *[
            ref
            for values in role_objects.values()
            for _object_id, binding in values
            for ref in binding.get("evidence_refs", [])
            if isinstance(ref, str) and ref
        ]]))
        mapping_evidence = "semantic-scene-evidence-" + sha256_value({"scene_id": scene_id, "refs": scene_refs})[:16]
        scene_refs.append(mapping_evidence)
        bindings: list[dict[str, object]] = []
        for role, expected_labels in (("REACTANT", reactant_labels), ("PRODUCT", product_labels)):
            for label, (object_id, binding) in zip(expected_labels, role_objects[role], strict=True):
                structure = structures.get(object_id)
                if not isinstance(structure, dict):
                    return None, [], {
                        "text_event_id": event_id,
                        "figure_id": figure_id,
                        "status": "LABEL_UNRESOLVED",
                        "reason": "VISUAL_LABEL_REFERENCES_UNKNOWN_STRUCTURE_OBJECT",
                        "evidence_refs": scene_refs,
                    }
                row = self._mapping_row(
                    structure=structure,
                    role=role,
                    event=event,
                    status="MULTIMODAL_CONFIRMED",
                    evidence=scene_refs,
                    external_labels={object_id: binding},
                )
                row["binding_basis"] = [
                    "EXPLICIT_TEXT_REACTION_EVENT_ROLE",
                    "UNIQUE_CONFIRMED_VISUAL_LABEL_BINDING",
                    "NO_ARROW_DIRECTION_DEPENDENCY",
                ]
                bindings.append(row)
        by_role = {
            role: [row for row in bindings if row.get("reaction_role") == role]
            for role in ("REACTANT", "PRODUCT")
        }
        return {
            "provisional_reaction_id": scene_id,
            "text_event_id": event_id,
            "topology_reaction_id": None,
            "figure_id": figure_id,
            "reactant_bindings": by_role["REACTANT"],
            "product_bindings": by_role["PRODUCT"],
            "conditions": dict(event.get("conditions", {})),
            "confidence": 0.98,
            "provenance_ids": scene_refs,
            "status": "MULTIMODAL_CONFIRMED",
            "scene_kind": "SEMANTIC_SCENE",
            "semantic_scene_id": scene_id,
            "semantic_role_evidence": {
                "status": "TEXT_REACTION_ROLE_CONFIRMED",
                "source_event_id": event_id,
                "evidence_refs": event_refs,
            },
            "visual_topology_evidence": {
                "status": "NOT_AVAILABLE",
                "diagnostic_topology_reaction_ids": diagnostic_ids,
                "evidence_refs": list(dict.fromkeys(visual_refs)),
                "reason": "TOPOLOGY_RETAINED_AS_DIAGNOSTIC_ONLY;_TEXT_EVENT_ESTABLISHES_ROLES",
            },
        }, bindings, None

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
        external_labels: dict[str, dict[str, Any]],
    ) -> dict[str, object]:
        label = self._observed_label(structure, external_labels)
        label_status = self._label_status(structure, external_labels)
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
            "label_status": label_status,
        }

    def execute(self, context, inputs: dict[str, dict[str, Any]]) -> ModuleExecution:
        semantics, topology, labels, semantic_ref, topology_ref, labels_ref = self._resolve_inputs(inputs)
        self._validate(semantics, topology)
        document_id = str(semantics["document_id"])
        output_path = context.artifact_dir / self.stage_id / "multimodal_mapping.json"
        structures = {str(item["structure_object_id"]): item for item in topology["structure_objects"] if isinstance(item, dict)}
        figures = {str(item["figure_id"]): item for item in topology["figures"] if isinstance(item, dict)}
        external_labels: dict[str, dict[str, Any]] = {}
        if labels is not None:
            candidates: dict[str, list[dict[str, Any]]] = {}
            # FigureLabelResolver v2 is the sole formal hand-off.  Raw OCR,
            # geometry hypotheses and sequence hints are intentionally not
            # consumed by multimodal mapping.
            for binding in labels.get("bindings", []):
                if not isinstance(binding, dict) or binding.get("mapping_status") != "MAPPING_CONFIRMED":
                    continue
                object_id, label = binding.get("figure_object_id"), binding.get("label_normalized")
                if isinstance(object_id, str) and isinstance(label, str) and label:
                    candidates.setdefault(object_id, []).append(binding)
            external_labels = {object_id: rows[0] for object_id, rows in candidates.items() if len(rows) == 1}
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
            local_reactants = [self._observed_label(item, external_labels) for item in reactant_objects]
            local_products = [self._observed_label(item, external_labels) for item in product_objects]
            local_label_statuses = [self._label_status(item, external_labels) for item in [*reactant_objects, *product_objects]]
            candidates = self._candidate_events(figure=figure, events=events)
            exact = [event for event in candidates if self._event_matches_labels(event, local_reactants, local_products)]
            selected: dict[str, Any] | None = exact[0] if len(exact) == 1 else None

            if len(exact) > 1:
                event_status = "LABEL_MAPPING_CONFLICT"
                reason = "MULTIPLE_TEXT_EVENTS_MATCH_FIGURE_AND_LOCAL_LABELS"
            elif selected is not None and selected.get("status") == "TEXT_CONFIRMED" and topology_reaction.get("status") == "TOPOLOGY_CONFIRMED":
                event_status = "MULTIMODAL_CONFIRMED"
                reason = None
            elif any(status in {"LABEL_UNRESOLVED", "LABEL_CONFLICT"} for status in local_label_statuses):
                event_status = "LABEL_UNRESOLVED"
                reason = "LOCAL_COMPOUND_LABEL_UNRESOLVED"
            elif any(label is None for label in local_reactants + local_products):
                event_status = "REVIEW_REQUIRED"
                reason = "LABEL_NOT_PRESENT_TEXT_EVENT_NOT_UNIQUELY_BOUND"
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
            for structure in [*reactant_objects, *product_objects]:
                binding = external_labels.get(str(structure.get("structure_object_id")))
                if binding is not None:
                    combined_evidence.extend(str(item) for item in binding.get("evidence_refs", []) if isinstance(item, str))
            if selected is not None:
                combined_evidence.extend(str(item) for item in selected.get("evidence_refs", []) if isinstance(item, str))
            mapping_evidence = f"mapping-evidence-{sha256_value({'topology': topology_reaction.get('reaction_id'), 'event': selected.get('event_id') if selected else None, 'status': event_status})[:16]}"
            combined_evidence.append(mapping_evidence)
            reactant_bindings = [self._mapping_row(structure=item, role="REACTANT", event=selected, status=event_status if self._observed_label(item, external_labels) is not None else "LABEL_UNRESOLVED", evidence=combined_evidence, external_labels=external_labels) for item in reactant_objects]
            product_bindings = [self._mapping_row(structure=item, role="PRODUCT", event=selected, status=event_status if self._observed_label(item, external_labels) is not None else "LABEL_UNRESOLVED", evidence=combined_evidence, external_labels=external_labels) for item in product_objects]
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
                    "scene_kind": "TOPOLOGY_ASSISTED",
                    "semantic_scene_id": None,
                    "semantic_role_evidence": {
                        "status": "TEXT_REACTION_ROLE_CONFIRMED" if selected is not None and selected.get("status") == "TEXT_CONFIRMED" else "ROLE_UNRESOLVED",
                        "source_event_id": selected.get("event_id") if selected is not None and isinstance(selected.get("event_id"), str) else None,
                        "evidence_refs": [value for value in (selected.get("evidence_refs", []) if selected is not None else []) if isinstance(value, str) and value],
                    },
                    "visual_topology_evidence": {
                        "status": "SUPPORTS_SEMANTIC_RELATION" if topology_reaction.get("status") == "TOPOLOGY_CONFIRMED" else "NOT_AVAILABLE",
                        "diagnostic_topology_reaction_ids": [str(topology_reaction["reaction_id"])],
                        "evidence_refs": [value for value in topology_reaction.get("evidence_refs", []) if isinstance(value, str) and value],
                        "reason": None if topology_reaction.get("status") == "TOPOLOGY_CONFIRMED" else "PHYSICAL_TOPOLOGY_NOT_CONFIRMED",
                    },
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

        # A reusable Scope template is not a prerequisite for a reaction.
        # When a confirmed text event names one figure and every role label
        # has exactly one visual binding, create a local semantic scene.  It
        # supersedes an arrow-driven diagnostic row for the same text event so
        # that an uncertain, curved, or absent arrow cannot keep an otherwise
        # complete semantic reaction from moving downstream.
        labels_by_figure = self._external_label_index(
            figures=figures,
            structures=structures,
            external_labels=external_labels,
        )
        for event in events:
            event_id = event.get("event_id") if isinstance(event.get("event_id"), str) else None
            if not event_id or not self._event_visual_refs(event):
                continue
            event_rows = [
                row for row in provisional
                if row.get("text_event_id") == event_id and row.get("scene_kind") == "TOPOLOGY_ASSISTED"
            ]
            if any(row.get("status") == "MULTIMODAL_CONFIRMED" for row in event_rows):
                # A topology-assisted scene already has the semantic role
                # evidence and a confirmed visual support record.  Do not
                # duplicate it with a second graph candidate.
                continue
            scene, scene_bindings, scene_issue = self._semantic_scene(
                event=event,
                figures=figures,
                structures=structures,
                labels_by_figure=labels_by_figure,
                diagnostic_rows=event_rows,
            )
            if scene is None:
                if scene_issue is not None:
                    unresolved.append(scene_issue)
                continue
            superseded_ids = {
                str(row["topology_reaction_id"])
                for row in event_rows
                if isinstance(row.get("topology_reaction_id"), str)
            }
            if superseded_ids:
                provisional = [
                    row for row in provisional
                    if row.get("topology_reaction_id") not in superseded_ids
                ]
                unresolved = [
                    row for row in unresolved
                    if row.get("topology_reaction_id") not in superseded_ids
                ]
            mappings.extend(scene_bindings)
            provisional.append(scene)
            scene_id = str(scene["semantic_scene_id"])
            provenance.append(
                {
                    "evidence_id": f"semantic-scene-{sha256_value(scene_id)[:16]}",
                    "producer": self.stage_id,
                    "source_type": "TEXT_SEMANTIC_ROLE_TO_UNIQUE_VISUAL_LABEL_BINDING",
                    "source_ref": f"{semantic_ref or 'semantic_parser_artifact'}|{labels_ref or 'figure_labels_not_supplied'}",
                    "source_hash": sha256_value({"semantic_scene_id": scene_id, "event_id": event_id}),
                    "page": None,
                    "bbox": None,
                    "field_paths": ["data.mappings", "data.provisional_reactions"],
                    "notes": "Text/table/caption semantics established the participant roles. Physical topology was retained only as diagnostic evidence and did not select a role or direction.",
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
            "source_figure_labels_path": labels_ref,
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
