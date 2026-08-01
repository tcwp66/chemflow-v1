"""Fuse Scope semantics only from formal figure-level label mappings.

This module does not OCR labels and does not complete a numbering sequence.  It
uses visual topology for roles, semantic/caption evidence for a scope claim,
and the FigureLabelResolver's unique mappings for displayed instances.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
import re
from pathlib import Path
from typing import Any

from chem_workflow.interfaces.base_module import BaseModule, ModuleExecution
from chem_workflow.io import load_json, sha256_value
from chem_workflow.modules.figure_label_resolver.general import clean_text
from chem_workflow.schemas.scope_semantics import SCHEMA_NAME, SCOPE_SEMANTICS_SCHEMA
from chem_workflow.statuses.common import ModuleStatus


RESOLVER_VERSION = "scope-semantic-resolver-2.0.0"


@dataclass(frozen=True)
class ScopeSemanticSettings:
    document_layout_path: Path
    chemical_semantics_path: Path
    reaction_topology_path: Path
    figure_labels_path: Path
    figure_ids: tuple[str, ...] = ()
    structure_label_mapping_path: Path | None = None


def _data(path: Path, expected_schema: str) -> dict[str, Any]:
    value = load_json(path)
    if not isinstance(value, dict) or value.get("schema_name") not in {None, expected_schema}:
        raise ValueError(f"{path} does not match expected schema {expected_schema}.")
    data = value.get("data", value)
    if not isinstance(data, dict):
        raise ValueError(f"{path} does not carry a public data payload.")
    return data


def _semantic_templates_for_figure(semantics: dict[str, Any], figure: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    caption = "\n".join(str(item) for item in figure.get("caption_text", []) if isinstance(item, str)).casefold()
    scopes: list[dict[str, Any]] = []
    conditions: list[dict[str, Any]] = []
    for key, destination, status in (("scope_relation_templates", scopes, "SCOPE_RELATION_TEMPLATE_CONFIRMED"), ("condition_templates", conditions, "CONDITION_TEMPLATE_CONFIRMED")):
        for template in semantics.get(key, []):
            references = template.get("figure_refs") if isinstance(template, dict) else None
            if not isinstance(template, dict) or template.get("status") != status or not isinstance(references, list):
                continue
            if any(isinstance(reference, str) and reference.casefold() in caption for reference in references):
                destination.append(template)
    return scopes, conditions


def _caption_scope_evidence(figure: dict[str, Any], template_label: str) -> tuple[list[str], list[str], list[str]]:
    caption = "\n".join(str(item) for item in figure.get("caption_text", []) if isinstance(item, str))
    refs = [str(item) for item in figure.get("evidence_refs", []) if isinstance(item, str)]
    scope = refs if re.search(r"\bscope\b", caption, re.IGNORECASE) else []
    # A literal template-label mention proves caption linkage but never assigns
    # a lower card's role by itself.
    seed = refs if template_label and re.search(rf"(?<![A-Za-z0-9]){re.escape(template_label)}(?![A-Za-z0-9])", caption, re.IGNORECASE) else []
    conditions = refs if re.search(r"\bconditions?\b", caption, re.IGNORECASE) else []
    return scope, seed, conditions


def _shared_conditions(figure: dict[str, Any], templates: list[dict[str, Any]]) -> dict[str, object]:
    """Retain conditions as evidence; extraction belongs to semantic parsing."""

    return {
        "raw_caption": "\n".join(str(item) for item in figure.get("caption_text", []) if isinstance(item, str)),
        "semantic_template_ids": [str(item.get("template_id") or item.get("condition_template_id") or "") for item in templates],
        "evidence_refs": list(dict.fromkeys([str(ref) for item in templates for ref in item.get("evidence_refs", []) if isinstance(ref, str)] + [str(ref) for ref in figure.get("evidence_refs", []) if isinstance(ref, str)])),
    }


def _suffix_for_template(label: str, template: str) -> str | None:
    """Infer a counterpart only from visibly shared literal template text."""

    value, base = clean_text(label), clean_text(template)
    if not base or value == base or not value.casefold().startswith(base.casefold()):
        return None
    suffix = value[len(base):]
    return suffix if suffix and re.fullmatch(r"[A-Za-z0-9'()\-]+", suffix) else None


class ScopeSemanticResolver(BaseModule):
    stage_id = "scope_semantic_resolver"
    schema_name = SCHEMA_NAME
    output_schema = SCOPE_SEMANTICS_SCHEMA
    public_artifact_filename = "scope_semantics.json"

    def __init__(self, settings: ScopeSemanticSettings) -> None:
        self.settings = settings

    def empty_data(self) -> dict[str, Any]:
        return {"document_id": "unavailable", "source_layout_path": "unavailable", "source_semantics_path": "unavailable", "source_topology_path": "unavailable", "source_figure_labels_path": "unavailable", "source_structure_label_mapping_path": None, "resolver_version": RESOLVER_VERSION, "topology_fusion": {"source_topology_status": "TOPOLOGY_NOT_EVALUATED", "status": "TOPOLOGY_NOT_SCOPE", "evidence_refs": [], "reason": "NO_SCOPE_SEMANTICS"}, "template_relations": [], "instance_assignments": [], "unresolved_objects": [], "status_summary": {"NO_SCOPE_SEMANTICS": 1}, "document_status": "NO_SCOPE_SEMANTICS"}

    def _mapping_data(self, labels: dict[str, Any]) -> tuple[dict[str, Any] | None, Path | None]:
        path = self.settings.structure_label_mapping_path
        if path is None:
            observed = labels.get("structure_label_mapping_path")
            path = Path(observed) if isinstance(observed, str) and observed else None
        if path is None or not path.is_file():
            return None, None
        return _data(path.resolve(), "chem_workflow.structure_label_mapping"), path.resolve()

    @staticmethod
    def _formal_mappings(mapping_data: dict[str, Any] | None) -> dict[str, list[dict[str, Any]]]:
        output: dict[str, list[dict[str, Any]]] = defaultdict(list)
        if mapping_data is None:
            return output
        for row in mapping_data.get("mappings", []):
            if isinstance(row, dict) and row.get("mapping_status") == "MAPPING_CONFIRMED" and isinstance(row.get("figure_id"), str):
                output[str(row["figure_id"])].append(row)
        return output

    def execute(self, context, inputs: dict[str, dict[str, Any]]) -> ModuleExecution:
        del inputs
        paths = {"layout": self.settings.document_layout_path.resolve(), "semantics": self.settings.chemical_semantics_path.resolve(), "topology": self.settings.reaction_topology_path.resolve(), "labels": self.settings.figure_labels_path.resolve()}
        layout = _data(paths["layout"], "chem_workflow.document_layout")
        semantics = _data(paths["semantics"], "chem_workflow.chemical_semantics")
        topology = _data(paths["topology"], "chem_workflow.reaction_topology")
        labels = _data(paths["labels"], "chem_workflow.figure_labels")
        mapping_data, mapping_path = self._mapping_data(labels)
        ids = {str(item.get("document_id")) for item in (layout, semantics, topology, labels, mapping_data) if isinstance(item, dict)}
        if len(ids) != 1 or "None" in ids:
            raise ValueError("All scope semantic input artifacts must share one document_id.")
        figures = {str(item["figure_id"]): item for item in topology.get("figures", []) if isinstance(item, dict) and isinstance(item.get("figure_id"), str)}
        arrows = {str(item.get("arrow_id")): item for item in topology.get("arrow_objects", []) if isinstance(item, dict) and isinstance(item.get("arrow_id"), str)}
        observations = {str(item.get("label_id") or item.get("label_observation_id")): item for item in labels.get("labels", []) if isinstance(item, dict) and isinstance(item.get("label_id") or item.get("label_observation_id"), str)}
        mappings_by_figure = self._formal_mappings(mapping_data)
        layout_data: dict[str, Any] = {}
        layout_path = labels.get("figure_layout_path")
        if isinstance(layout_path, str) and Path(layout_path).is_file():
            layout_data = _data(Path(layout_path), "chem_workflow.figure_layout")
        layout_rows = {str(item.get("figure_id")): item for item in layout_data.get("figures", []) if isinstance(item, dict) and isinstance(item.get("figure_id"), str)}
        template_relations: list[dict[str, Any]] = []
        assignments: list[dict[str, Any]] = []
        unresolved: list[dict[str, Any]] = []
        provenance: list[dict[str, Any]] = []

        for reaction in topology.get("figure_reactions", []):
            if not isinstance(reaction, dict) or not isinstance(reaction.get("figure_id"), str):
                continue
            figure_id = str(reaction["figure_id"])
            if self.settings.figure_ids and figure_id not in self.settings.figure_ids:
                continue
            figure = figures.get(figure_id)
            if figure is None:
                continue
            if mapping_data is None:
                unresolved.append({"figure_id": figure_id, "topology_reaction_id": reaction.get("reaction_id"), "status": "SCOPE_SEMANTICS_REVIEW_REQUIRED", "reason": "FORMAL_STRUCTURE_LABEL_MAPPING_REQUIRED"})
                continue
            mappings = mappings_by_figure.get(figure_id, [])
            figure_mapping_unresolved = [
                row for row in mapping_data.get("unresolved_objects", [])
                if isinstance(row, dict) and row.get("figure_id") == figure_id
            ]
            by_object: dict[str, list[dict[str, Any]]] = defaultdict(list)
            for row in mappings:
                object_id = row.get("figure_object_id") or row.get("structure_object_id")
                if isinstance(object_id, str):
                    by_object[object_id].append(row)
            reactant_ids, product_ids = reaction.get("reactant_object_ids"), reaction.get("product_object_ids")
            reactant_binding = by_object.get(reactant_ids[0], []) if isinstance(reactant_ids, list) and len(reactant_ids) == 1 and isinstance(reactant_ids[0], str) else []
            product_binding = by_object.get(product_ids[0], []) if isinstance(product_ids, list) and len(product_ids) == 1 and isinstance(product_ids[0], str) else []
            physical_arrows = [
                arrows[arrow_id]
                for arrow_id in reaction.get("arrow_ids", []) if isinstance(arrow_id, str) and arrow_id in arrows
                and arrows[arrow_id].get("status") == "ARROW_DETECTED"
                and isinstance(arrows[arrow_id].get("bbox"), list) and len(arrows[arrow_id]["bbox"]) == 4
                and arrows[arrow_id].get("direction") not in {None, "UNKNOWN"}
            ] if isinstance(reaction.get("arrow_ids"), list) else []
            if len(physical_arrows) != 1:
                unresolved.append({"figure_id": figure_id, "topology_reaction_id": reaction.get("reaction_id"), "status": "SCOPE_SEMANTICS_REVIEW_REQUIRED", "reason": "PHYSICAL_TEMPLATE_ARROW_REQUIRED"})
                continue
            direction = physical_arrows[0].get("direction")
            if reaction.get("direction") not in {None, direction}:
                unresolved.append({"figure_id": figure_id, "topology_reaction_id": reaction.get("reaction_id"), "status": "SCOPE_SEMANTICS_REVIEW_REQUIRED", "reason": "TEMPLATE_ARROW_DIRECTION_CONFLICT"})
                continue
            if len(reactant_binding) != 1 or len(product_binding) != 1 or not isinstance(direction, str) or direction == "UNKNOWN":
                unresolved.append({"figure_id": figure_id, "topology_reaction_id": reaction.get("reaction_id"), "status": "SCOPE_SEMANTICS_REVIEW_REQUIRED", "reason": "AMBIGUOUS_TEMPLATE_LABEL_OR_DIRECTION"})
                continue
            reactant, product = reactant_binding[0], product_binding[0]
            reactant_label = reactant.get("compound_label")
            product_label = product.get("compound_label")
            if not isinstance(reactant_label, str) or not isinstance(product_label, str):
                unresolved.append({"figure_id": figure_id, "topology_reaction_id": reaction.get("reaction_id"), "status": "SCOPE_SEMANTICS_REVIEW_REQUIRED", "reason": "FORMAL_TEMPLATE_LABEL_REQUIRED"})
                continue
            scopes, conditions = _semantic_templates_for_figure(semantics, figure)
            matching_scopes = [
                item for item in scopes
                if str(item.get("source_series") or "").casefold() == reactant_label.casefold()
                and str(item.get("product_series") or "").casefold() == product_label.casefold()
            ]
            if len(matching_scopes) > 1:
                unresolved.append({"figure_id": figure_id, "topology_reaction_id": reaction.get("reaction_id"), "status": "SCOPE_SEMANTICS_REVIEW_REQUIRED", "reason": "UNIQUE_CAPTION_LINKED_SCOPE_TEMPLATE_REQUIRED"})
                continue
            caption_refs, seed_refs, caption_condition_refs = _caption_scope_evidence(figure, reactant_label)
            scope_refs = list(dict.fromkeys([*caption_refs, *[str(ref) for item in matching_scopes for ref in item.get("evidence_refs", []) if isinstance(ref, str)]]))
            condition_refs = list(dict.fromkeys([*caption_condition_refs, *[str(ref) for item in conditions for ref in item.get("evidence_refs", []) if isinstance(ref, str)]]))
            relation_id = f"scope-relation-{sha256_value({'figure': figure_id, 'reaction': reaction.get('reaction_id'), 'source': reactant_label or reactant.get('figure_object_id'), 'product': product_label or product.get('figure_object_id')})[:16]}"
            evidence_refs = list(dict.fromkeys([
                *scope_refs,
                *seed_refs,
                *condition_refs,
                *[str(ref) for ref in reaction.get("evidence_refs", []) if isinstance(ref, str)],
                *[str(ref) for ref in reactant.get("evidence_refs", []) if isinstance(ref, str)],
                *[str(ref) for ref in product.get("evidence_refs", []) if isinstance(ref, str)],
            ]))
            relation_status = "SCOPE_SEMANTICS_CONFIRMED" if scope_refs and condition_refs else "SCOPE_SEMANTICS_REVIEW_REQUIRED"
            relation_reason = None if relation_status == "SCOPE_SEMANTICS_CONFIRMED" else "SCOPE_TEXT_AND_CONDITION_EVIDENCE_REQUIRED"
            relation = {"scope_relation_id": relation_id, "figure_id": figure_id, "topology_reaction_id": reaction.get("reaction_id"), "direction": direction, "reactant_template": {"role": "REACTANT_TEMPLATE", "label": reactant_label, "figure_object_id": reactant.get("figure_object_id"), "segment_id": reactant.get("segment_id"), "is_explicitly_drawn": True, "evidence_refs": list(reactant.get("evidence_refs", []))}, "product_template": {"role": "PRODUCT_TEMPLATE", "label": product_label, "figure_object_id": product.get("figure_object_id"), "segment_id": product.get("segment_id"), "is_explicitly_drawn": True, "evidence_refs": list(product.get("evidence_refs", []))}, "caption_scope_evidence": scope_refs, "condition_seed_evidence": condition_refs, "product_text_evidence": [str(ref) for item in matching_scopes for ref in item.get("evidence_refs", []) if isinstance(ref, str)], "shared_conditions": _shared_conditions(figure, conditions), "evidence_refs": evidence_refs, "status": relation_status, "reason": relation_reason}
            template_relations.append(relation)
            if relation_status != "SCOPE_SEMANTICS_CONFIRMED":
                unresolved.append({"figure_id": figure_id, "scope_relation_id": relation_id, "status": relation_status, "reason": relation_reason})
                continue
            if figure_mapping_unresolved:
                unresolved.append({"figure_id": figure_id, "scope_relation_id": relation_id, "status": "SCOPE_SEMANTICS_REVIEW_REQUIRED", "reason": "FORMAL_LABEL_MAPPING_INCOMPLETE", "unresolved_mapping_count": len(figure_mapping_unresolved)})
                continue
            layout_row = layout_rows.get(figure_id, {})
            object_regions = {str(item.get("structure_object_id")): str(item.get("region_role")) for item in layout_row.get("objects", []) if isinstance(item, dict)}
            template_ids = {str(reactant.get("figure_object_id") or reactant.get("structure_object_id")), str(product.get("figure_object_id") or product.get("structure_object_id"))}
            member_mappings = [row for row in mappings if str(row.get("figure_object_id") or row.get("structure_object_id")) not in template_ids and object_regions.get(str(row.get("figure_object_id") or row.get("structure_object_id")), "INSTANCE") == "INSTANCE"]
            labels_seen: set[str] = set()
            relation_assignment_start = len(assignments)
            for member in member_mappings:
                member_label = str(member["compound_label"])
                suffix = _suffix_for_template(member_label, product_label)
                if suffix is None:
                    unresolved.append({"figure_id": figure_id, "scope_relation_id": relation_id, "status": "SCOPE_SEMANTICS_REVIEW_REQUIRED", "reason": "INSTANCE_LABEL_DOES_NOT_SHARE_VISIBLE_PRODUCT_TEMPLATE", "mapping_id": member.get("binding_id"), "label": member_label})
                    continue
                if member_label in labels_seen:
                    unresolved.append({"figure_id": figure_id, "scope_relation_id": relation_id, "status": "SCOPE_SEMANTICS_REVIEW_REQUIRED", "reason": "DUPLICATE_FORMAL_PRODUCT_LABEL", "label": member_label})
                    continue
                labels_seen.add(member_label)
                instance_id = f"scope-instance-{sha256_value({'relation': relation_id, 'mapping': member.get('binding_id')})[:16]}"
                assignment = {"scope_instance_id": instance_id, "scope_relation_id": relation_id, "figure_id": figure_id, "label": member_label, "label_prefix": product_label, "label_suffix": suffix, "role": "PRODUCT_INSTANCE", "template_role": "PRODUCT_TEMPLATE", "segment_id": member.get("segment_id"), "figure_object_id": member.get("figure_object_id"), "is_explicitly_drawn": True, "implied_counterpart_label": f"{reactant_label}{suffix}", "implied_counterpart_role": "REACTANT_INSTANCE", "counterpart_is_explicitly_drawn": False, "relationship_status": "SERIES_TEMPLATE_INFERRED_PAIR", "evidence_refs": list(dict.fromkeys([*evidence_refs, *[str(ref) for ref in member.get("evidence_refs", []) if isinstance(ref, str)]])), "status": "SCOPE_SEMANTICS_CONFIRMED"}
                assignments.append(assignment)
                provenance.append({"evidence_id": f"scope-instance-evidence-{sha256_value(instance_id)[:16]}", "producer": self.stage_id, "source_type": "FORMAL_GLOBAL_STRUCTURE_LABEL_MAPPING_AND_TOPOLOGY", "source_ref": f"{paths['topology']}|{paths['labels']}|{mapping_path}|{paths['semantics']}", "source_hash": sha256_value({"relation": relation_id, "binding": member.get("binding_id")}), "page": int(figure["page_number"]), "bbox": figure.get("page_bbox"), "field_paths": ["data.template_relations", "data.instance_assignments"], "notes": "Displayed instance has a unique formal figure-label mapping; counterpart remains a label-only inferred relation."})
            expected_mentions = {str(mention.get("compound_label")) for item in matching_scopes for mention in item.get("product_label_mentions", []) if isinstance(mention, dict) and isinstance(mention.get("compound_label"), str)}
            missing_explicit_mentions = sorted(expected_mentions - labels_seen)
            if missing_explicit_mentions:
                for assignment in assignments[relation_assignment_start:]:
                    assignment["status"] = "SCOPE_SEMANTICS_REVIEW_REQUIRED"
                unresolved.append({"figure_id": figure_id, "scope_relation_id": relation_id, "status": "SCOPE_SEMANTICS_REVIEW_REQUIRED", "reason": "EXPLICIT_TEXT_LABEL_MENTION_NOT_FORMALLY_MAPPED", "missing_product_labels": missing_explicit_mentions})

        relation_statuses, instance_statuses = Counter(str(item["status"]) for item in template_relations), Counter(str(item["status"]) for item in assignments)
        if assignments and not unresolved:
            document_status, status = "SCOPE_SEMANTICS_CONFIRMED", ModuleStatus.SUCCESS
        elif template_relations or unresolved:
            document_status, status = "REVIEW_REQUIRED", ModuleStatus.REVIEW_REQUIRED
        else:
            document_status, status = "NO_SCOPE_SEMANTICS", ModuleStatus.NO_DATA
        summary = Counter({document_status: 1}); summary.update(relation_statuses); summary.update(instance_statuses)
        for item in unresolved:
            summary[str(item["status"])] += 1
        data = {"document_id": ids.pop(), "source_layout_path": str(paths["layout"]), "source_semantics_path": str(paths["semantics"]), "source_topology_path": str(paths["topology"]), "source_figure_labels_path": str(paths["labels"]), "source_structure_label_mapping_path": str(mapping_path) if mapping_path else None, "resolver_version": RESOLVER_VERSION, "topology_fusion": {"source_topology_status": str(topology.get("document_status") or "TOPOLOGY_PARTIAL"), "status": "TOPOLOGY_CONFIRMED" if document_status == "SCOPE_SEMANTICS_CONFIRMED" else "TOPOLOGY_REVIEW_REQUIRED", "evidence_refs": sorted({str(ref) for relation in template_relations if relation.get("status") == "SCOPE_SEMANTICS_CONFIRMED" for ref in relation.get("evidence_refs", []) if isinstance(ref, str)}), "reason": None if document_status == "SCOPE_SEMANTICS_CONFIRMED" else "SCOPE_FUSION_INCOMPLETE"}, "template_relations": template_relations, "instance_assignments": assignments, "unresolved_objects": unresolved, "status_summary": dict(sorted(summary.items())), "document_status": document_status}
        context.prepare()
        return ModuleExecution(status=status, data=data, provenance=provenance, issues=[], metrics={"template_relation_count": len(template_relations), "product_instance_count": len(assignments), "unresolved_count": len(unresolved), "formal_mapping_source": str(mapping_path) if mapping_path else None})
