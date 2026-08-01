"""Fail-closed pairing for a substrate scope backed by scope semantics.

This module uses only public JSON evidence plus a pinned RDKit worker.  It does
not run OCSR, select candidates, or release a structure.  A new reactant
SMILES can be *proposed* only by the deterministic inverse of a delta observed
between the validated top-template structures, and the resulting pair remains
non-releasing until the normal validation/visual gates run.
"""

from __future__ import annotations

import json
import subprocess
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from chem_workflow.interfaces.base_module import BaseModule, ModuleExecution
from chem_workflow.io import atomic_write_json, load_json, sha256_value
from chem_workflow.schemas.series_reactions import SCHEMA_NAME, SERIES_REACTIONS_SCHEMA
from chem_workflow.statuses.common import ModuleStatus


RESOLVER_VERSION = "series-reaction-resolver-1.1.0"


@dataclass(frozen=True)
class SeriesReactionSettings:
    document_layout_path: Path
    chemical_semantics_path: Path
    reaction_topology_path: Path
    figure_labels_path: Path
    # Scope semantics is intentionally optional in the Python constructor for
    # source compatibility.  It is required to infer any pair: without it this
    # module returns explicit non-releasing NO_SERIES_EVIDENCE rather than
    # falling back to caption text or a fixed 1/2 convention.
    scope_semantics_path: Path | None = None
    validated_structures_path: Path | None = None
    rdkit_command: tuple[str, ...] = ()
    rdkit_timeout_seconds: int = 60
    figure_ids: tuple[str, ...] = ()


class SeriesRdkitProvider(Protocol):
    def run(self, request: dict[str, object]) -> dict[str, object]: ...


class DisabledSeriesRdkit:
    def run(self, request: dict[str, object]) -> dict[str, object]:
        del request
        return {"status": "RDKIT_NOT_CONFIGURED"}


class JsonCommandSeriesRdkit:
    def __init__(self, command: tuple[str, ...], timeout_seconds: int) -> None:
        self.command = command
        self.timeout_seconds = timeout_seconds

    def run(self, request: dict[str, object]) -> dict[str, object]:
        try:
            completed = subprocess.run(list(self.command), input=json.dumps(request, ensure_ascii=False).encode("utf-8"), stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=self.timeout_seconds, check=False)
        except subprocess.TimeoutExpired:
            return {"status": "RDKIT_TIMEOUT"}
        if completed.returncode != 0:
            return {"status": "RDKIT_FAILED", "error": (completed.stderr or completed.stdout or b"").decode("utf-8", errors="replace")[:500]}
        try:
            output = json.loads(completed.stdout.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            output = None
        return output if isinstance(output, dict) else {"status": "RDKIT_INVALID_OUTPUT"}


def _data(path: Path, expected_schema: str) -> dict[str, Any]:
    value = load_json(path)
    if not isinstance(value, dict):
        raise ValueError(f"{path} is not a JSON object.")
    if value.get("schema_name") not in {None, expected_schema}:
        raise ValueError(f"{path} does not match expected schema {expected_schema}.")
    data = value.get("data", value)
    if not isinstance(data, dict):
        raise ValueError(f"{path} does not carry a public data payload.")
    return data


def _validated_structures(data: dict[str, Any] | None) -> list[dict[str, Any]]:
    if data is None:
        return []
    rows = data.get("validated_structures")
    if not isinstance(rows, list):
        return []
    # Input is accepted only after parse/sanitize; it may not yet be released
    # to a Reaction Graph.  This resolver itself is non-releasing.
    return [row for row in rows if isinstance(row, dict) and row.get("parse_pass") is True and row.get("sanitize_pass") is True and isinstance(row.get("canonical_smiles_isomeric"), str) and isinstance(row.get("segment_id"), str)]


class SeriesReactionResolver(BaseModule):
    stage_id = "series_reaction_resolver"
    schema_name = SCHEMA_NAME
    output_schema = SERIES_REACTIONS_SCHEMA

    def __init__(self, settings: SeriesReactionSettings, *, rdkit_provider: SeriesRdkitProvider | None = None) -> None:
        self.settings = settings
        self.rdkit_provider = rdkit_provider or (JsonCommandSeriesRdkit(settings.rdkit_command, settings.rdkit_timeout_seconds) if settings.rdkit_command else DisabledSeriesRdkit())

    def empty_data(self) -> dict[str, Any]:
        return {"document_id": "unavailable", "source_layout_path": "unavailable", "source_semantics_path": "unavailable", "source_topology_path": "unavailable", "source_figure_labels_path": "unavailable", "source_scope_semantics_path": None, "source_validated_structures_path": None, "resolver_version": RESOLVER_VERSION, "template_relations": [], "series_pairs": [], "unresolved_objects": [], "status_summary": {"NO_SERIES_EVIDENCE": 1}, "document_status": "NO_SERIES_EVIDENCE"}

    @staticmethod
    def _structure_for_binding(binding: dict[str, Any], structures: list[dict[str, Any]]) -> dict[str, Any] | None:
        segment_id = binding.get("segment_id")
        candidates = [item for item in structures if segment_id is not None and item.get("segment_id") == segment_id]
        return candidates[0] if len(candidates) == 1 else None

    def execute(self, context, inputs: dict[str, dict[str, Any]]) -> ModuleExecution:
        del inputs
        paths = {"layout": self.settings.document_layout_path.resolve(), "semantics": self.settings.chemical_semantics_path.resolve(), "topology": self.settings.reaction_topology_path.resolve(), "labels": self.settings.figure_labels_path.resolve()}
        layout, semantics, topology, labels = (_data(paths["layout"], "chem_workflow.document_layout"), _data(paths["semantics"], "chem_workflow.chemical_semantics"), _data(paths["topology"], "chem_workflow.reaction_topology"), _data(paths["labels"], "chem_workflow.figure_labels"))
        scope_path = self.settings.scope_semantics_path.resolve() if self.settings.scope_semantics_path else None
        scope = _data(scope_path, "chem_workflow.scope_semantics") if scope_path else None
        validated_path = self.settings.validated_structures_path.resolve() if self.settings.validated_structures_path else None
        validated = _data(validated_path, "chem_workflow.rdkit_validation") if validated_path else None
        document_ids = {str(item.get("document_id")) for item in (layout, semantics, topology, labels, scope, validated) if isinstance(item, dict)}
        if len(document_ids) != 1 or "None" in document_ids:
            raise ValueError("All series resolver input artifacts must share a document_id.")
        context.prepare()
        output_path = context.artifact_dir / self.stage_id / "series_reactions.json"
        structures = _validated_structures(validated)
        template_rows: list[dict[str, Any]] = []
        pairs: list[dict[str, Any]] = []
        unresolved: list[dict[str, Any]] = []
        issues: list[dict[str, Any]] = []
        provenance: list[dict[str, Any]] = []

        if scope is None:
            issues.append({"code": "SCOPE_SEMANTICS_REQUIRED", "message": "Series pairing consumes ScopeSemanticResolver output; caption-only and fixed-prefix fallback are disabled.", "severity": "WARNING", "details": {}})
        for scope_relation in scope.get("template_relations", []) if isinstance(scope, dict) else []:
            if not isinstance(scope_relation, dict) or scope_relation.get("status") != "SCOPE_SEMANTICS_CONFIRMED" or not isinstance(scope_relation.get("figure_id"), str):
                continue
            figure_id = str(scope_relation["figure_id"])
            if self.settings.figure_ids and figure_id not in self.settings.figure_ids:
                continue
            reactant_template = scope_relation.get("reactant_template")
            product_template = scope_relation.get("product_template")
            if not isinstance(reactant_template, dict) or not isinstance(product_template, dict):
                continue
            reactant_structure = self._structure_for_binding(reactant_template, structures)
            product_structure = self._structure_for_binding(product_template, structures)
            template_id = f"series-template-{sha256_value({'scope_relation': scope_relation.get('scope_relation_id')})[:16]}"
            template_evidence = [str(item) for item in scope_relation.get("evidence_refs", []) if isinstance(item, str)]
            delta: dict[str, object] | None = None
            template_status = "UNRESOLVED_PAIR"
            reason = "TEMPLATE_STRUCTURES_NOT_VALIDATED"
            if reactant_structure is not None and product_structure is not None:
                delta_result = self.rdkit_provider.run({"operation": "derive_delta", "reactant_smiles": reactant_structure["canonical_smiles_isomeric"], "product_smiles": product_structure["canonical_smiles_isomeric"]})
                if delta_result.get("status") == "DELTA_CONFIRMED":
                    delta = delta_result.get("reaction_delta") if isinstance(delta_result.get("reaction_delta"), dict) else None
                    template_status, reason = "SERIES_TEMPLATE_INFERRED_PAIR", "TEMPLATE_CARBONYL_REDUCTION_DELTA_CONFIRMED"
                else:
                    reason = str(delta_result.get("status") or "TEMPLATE_DELTA_UNRESOLVED")
                    issues.append({"code": reason, "message": "The template reaction delta was not uniquely established; no scope pair was inferred.", "severity": "WARNING", "details": {"figure_id": figure_id, "template_reaction_id": template_id}})
            template_rows.append({"template_reaction_id": template_id, "figure_id": figure_id, "topology_reaction_id": scope_relation.get("topology_reaction_id"), "direction": scope_relation.get("direction"), "caption_scope_evidence": bool(scope_relation.get("caption_scope_evidence")), "condition_seed_evidence": bool(scope_relation.get("condition_seed_evidence")), "reactant_label": reactant_template.get("label"), "product_label": product_template.get("label"), "reactant_structure_id": reactant_structure.get("structure_id") if reactant_structure else None, "product_structure_id": product_structure.get("structure_id") if product_structure else None, "reaction_delta": delta, "status": template_status, "reason": reason, "evidence_refs": template_evidence or [template_id]})
            assignments = [row for row in scope.get("instance_assignments", []) if isinstance(row, dict) and row.get("scope_relation_id") == scope_relation.get("scope_relation_id") and row.get("role") == "PRODUCT_INSTANCE" and row.get("status") == "SCOPE_SEMANTICS_CONFIRMED"]
            for assignment in assignments:
                product_label = str(assignment["label"])
                reactant_label = assignment.get("implied_counterpart_label")
                product_structure = self._structure_for_binding(assignment, structures)
                evidence_refs = list(dict.fromkeys([
                    *template_evidence,
                    *[str(item) for item in assignment.get("evidence_refs", []) if isinstance(item, str)],
                ])) or [template_id]
                validation: dict[str, object] = {"scope_semantics_confirmed": True, "caption_scope_evidence": bool(scope_relation.get("caption_scope_evidence")), "condition_seed_evidence": bool(scope_relation.get("condition_seed_evidence")), "unique_topology_direction": scope_relation.get("direction") != "UNKNOWN", "template_delta_confirmed": delta is not None, "product_structure_validated": product_structure is not None, "inverse_status": "NOT_RUN"}
                status = "UNRESOLVED_PAIR"
                inferred_id = None
                if delta is not None and product_structure is not None:
                    inverse = self.rdkit_provider.run({"operation": "infer_inverse", "product_smiles": product_structure["canonical_smiles_isomeric"], "reaction_delta": delta})
                    validation.update(inverse)
                    if inverse.get("status") == "INVERSE_CONFIRMED" and inverse.get("heavy_atom_count_preserved") is True and inverse.get("connectivity_preserved") is True and inverse.get("sanitize_pass") is True:
                        status = "SERIES_TEMPLATE_INFERRED_PAIR"
                        inferred_id = f"inferred-reactant-{sha256_value({'template': template_id, 'product': product_structure['structure_id']})[:16]}"
                        validation["inferred_reactant_smiles"] = inverse.get("reactant_smiles")
                        validation["inferred_reactant_label_status"] = "LABEL_SERIES_INFERRED"
                    else:
                        validation["reason"] = str(inverse.get("status") or "INVERSE_UNRESOLVED")
                pair_id = f"series-pair-{sha256_value({'template': template_id, 'scope_instance': assignment.get('scope_instance_id')})[:16]}"
                pairs.append({"series_pair_id": pair_id, "figure_id": figure_id, "topology_reaction_id": scope_relation.get("topology_reaction_id"), "template_reaction_id": template_id, "reactant_label": reactant_label if status != "UNRESOLVED_PAIR" and isinstance(reactant_label, str) else None, "product_label": product_label, "reactant_structure_id": inferred_id, "product_structure_id": product_structure.get("structure_id") if product_structure else None, "relationship_status": status, "reaction_delta": delta, "validation": validation, "evidence_refs": evidence_refs, "status": status})
                provenance.append({"evidence_id": f"series-pair-{sha256_value(pair_id)[:16]}", "producer": self.stage_id, "source_type": "SCOPE_SEMANTICS_AND_RDKIT_DELTA", "source_ref": f"{scope_path}|{paths['topology']}|{paths['labels']}", "source_hash": sha256_value({"pair": pair_id, "template": template_id}), "page": None, "bbox": None, "field_paths": ["data.series_pairs"], "notes": f"status={status}; this is not explicit textual relation evidence."})
                if status == "UNRESOLVED_PAIR":
                    unresolved.append({"series_pair_id": pair_id, "figure_id": figure_id, "product_label": product_label, "status": "UNRESOLVED_PAIR", "reason": validation.get("reason") or reason})

        summary = Counter(str(row["status"]) for row in pairs)
        if pairs and not unresolved:
            document_status, module_status = "SERIES_PAIRS_CONFIRMED", ModuleStatus.SUCCESS
        elif template_rows or pairs:
            document_status, module_status = "REVIEW_REQUIRED", ModuleStatus.REVIEW_REQUIRED
        else:
            document_status, module_status = "NO_SERIES_EVIDENCE", ModuleStatus.NO_DATA
        data = {"document_id": document_ids.pop(), "source_layout_path": str(paths["layout"]), "source_semantics_path": str(paths["semantics"]), "source_topology_path": str(paths["topology"]), "source_figure_labels_path": str(paths["labels"]), "source_scope_semantics_path": str(scope_path) if scope_path else None, "source_validated_structures_path": str(validated_path) if validated_path else None, "resolver_version": RESOLVER_VERSION, "template_relations": template_rows, "series_pairs": pairs, "unresolved_objects": unresolved, "status_summary": dict(sorted(summary.items())), "document_status": document_status}
        atomic_write_json(output_path, data)
        return ModuleExecution(status=module_status, data=data, provenance=provenance, issues=issues, metrics={"template_count": len(template_rows), "series_pair_count": len(pairs), "inferred_pair_count": sum(row["status"] == "SERIES_TEMPLATE_INFERRED_PAIR" for row in pairs), "unresolved_pair_count": len(unresolved)})
