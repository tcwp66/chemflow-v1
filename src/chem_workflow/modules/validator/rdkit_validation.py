"""Deterministic RDKit validation and normalization without SMILES repair."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from chem_workflow.interfaces.base_module import BaseModule, ModuleExecution
from chem_workflow.io import atomic_write_json, load_json, sha256_value
from chem_workflow.modules.validator.rdkit_adapter import (
    DisabledRdkitValidationProvider,
    RdkitValidationProvider,
)
from chem_workflow.schemas.rdkit_validation import RDKIT_VALIDATION_SCHEMA, SCHEMA_NAME
from chem_workflow.statuses.common import ModuleStatus


VALIDATOR_VERSION = "rdkit-validation-1.0.1"
_NON_METAL_COMMON_ELEMENTS = {"H", "B", "C", "N", "O", "F", "Si", "P", "S", "Cl", "Br", "I"}
_ACCEPTED_SYMBOL_STATUSES = {"RESOLVED", "RESOLVED_FROM_TEXT"}
_DEFAULT_REACTION_TYPE_RULES = {
    "hydrogenation": "require_bond_order_decrease",
    "substitution": "require_bond_exchange",
    "cyclization": "require_bond_formation",
    "oxidation": "require_graph_change",
    "reduction": "require_graph_change",
}


@dataclass(frozen=True)
class RdkitValidationSettings:
    resolved_structures_path: Path
    # Individual RDKit validation is topology-independent.  These optional
    # inputs are consumed only for a later reaction-level comparison.
    reaction_topology_path: Path | None = None
    multimodal_mapping_path: Path | None = None
    chemical_semantics_path: Path | None = None
    symbol_definitions_path: Path | None = None
    mcs_timeout_seconds: int = 15
    minimum_mapped_atom_fraction: float = 0.45
    reaction_type_rules: dict[str, str] = field(default_factory=lambda: dict(_DEFAULT_REACTION_TYPE_RULES))
    emit_inchi: bool = True
    resume: bool = True
    force: bool = False
    structure_ids: tuple[str, ...] = ()
    reaction_ids: tuple[str, ...] = ()


def _read_data(path: Path) -> dict[str, Any]:
    value = load_json(path)
    if not isinstance(value, dict):
        raise ValueError(f"Expected a JSON object: {path}")
    data = value.get("data", value)
    if not isinstance(data, dict):
        raise ValueError(f"Expected a public data object: {path}")
    return data


def _safe(value: str) -> str:
    return "".join(char if char.isalnum() or char in {"-", "_"} else "_" for char in value)


def _unique_strings(values: list[object]) -> list[str]:
    return list(dict.fromkeys(str(value) for value in values if isinstance(value, str) and value))


class RdkitChemicalValidator(BaseModule):
    """Validate only arbitration-selected structures, then compare mapped sides."""

    stage_id = "rdkit_validator"
    producer_module = "validator"
    schema_name = SCHEMA_NAME
    output_schema = RDKIT_VALIDATION_SCHEMA

    def __init__(self, settings: RdkitValidationSettings, *, provider: RdkitValidationProvider | None = None) -> None:
        self.settings = settings
        self.provider = provider or DisabledRdkitValidationProvider()

    def empty_data(self) -> dict[str, Any]:
        return {
            "document_id": "unavailable",
            "source_resolved_structures_path": "unavailable",
            "source_reaction_topology_path": "unavailable",
            "source_multimodal_mapping_path": "unavailable",
            "source_chemical_semantics_path": "unavailable",
            "source_symbol_definitions_path": None,
            "validator_version": VALIDATOR_VERSION,
            "rdkit_backend": self.provider.provenance_config(),
            "outputs": {
                "validated_structures": "unavailable",
                "validated_reactions": "unavailable",
                "rdkit_validation_report": "unavailable",
                "validation_review_queue": "unavailable",
            },
            "validated_structures": [],
            "validated_reactions": [],
            "review_queue": [],
            "status_summary": {"NO_STRUCTURES": 1},
            "document_status": "NO_STRUCTURES",
        }

    def execute(self, context, inputs: dict[str, dict[str, Any]]) -> ModuleExecution:
        del inputs
        paths = {"resolved": self.settings.resolved_structures_path.resolve()}
        if self.settings.reaction_topology_path is not None:
            paths["topology"] = self.settings.reaction_topology_path.resolve()
        if self.settings.multimodal_mapping_path is not None:
            paths["mapping"] = self.settings.multimodal_mapping_path.resolve()
        if self.settings.chemical_semantics_path is not None:
            paths["semantics"] = self.settings.chemical_semantics_path.resolve()
        if self.settings.symbol_definitions_path is not None:
            paths["symbols"] = self.settings.symbol_definitions_path.resolve()
        for name, path in paths.items():
            if not path.is_file():
                raise FileNotFoundError(f"{name} public JSON does not exist: {path}")
        source = {name: _read_data(path) for name, path in paths.items()}
        document_ids = {str(value["document_id"]) for value in source.values() if isinstance(value.get("document_id"), str) and value["document_id"]}
        if len(document_ids) != 1:
            raise ValueError("RDKit validator inputs must share exactly one document_id.")
        document_id = document_ids.pop()
        resolved_rows = [item for item in source["resolved"].get("structures", []) if isinstance(item, dict) and isinstance(item.get("structure_id"), str)]
        if self.settings.structure_ids:
            requested = set(self.settings.structure_ids)
            resolved_rows = [item for item in resolved_rows if str(item["structure_id"]) in requested]
        symbols_by_segment: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for item in source.get("symbols", {}).get("definitions", []):
            if isinstance(item, dict) and isinstance(item.get("segment_id"), str):
                symbols_by_segment[str(item["segment_id"])].append(item)
        explicit_metal_mentions = {
            str(item.get("label")).casefold()
            for item in source.get("semantics", {}).get("entities", [])
            if isinstance(item, dict) and item.get("entity_type") == "METAL" and isinstance(item.get("label"), str)
        }
        explicit_metal_mentions.update(
            str(value).casefold()
            for event in source.get("semantics", {}).get("reaction_events", [])
            if isinstance(event, dict)
            for value in event.get("metal", [])
            if isinstance(value, str)
        )

        context.prepare()
        artifact_dir = context.artifact_dir / self.stage_id
        checkpoint_dir = artifact_dir / "structure_checkpoints"
        structures: list[dict[str, Any]] = []
        issues: list[dict[str, Any]] = []
        provenance: list[dict[str, Any]] = []
        cache_hits = 0
        for row in sorted(resolved_rows, key=lambda item: str(item["structure_id"])):
            record, used_cache = self._validate_structure(
                row=row,
                symbols=symbols_by_segment.get(str(row.get("segment_id")), []),
                explicit_metal_mentions=explicit_metal_mentions,
                checkpoint_dir=checkpoint_dir,
            )
            structures.append(record)
            cache_hits += int(used_cache)
            provenance.append(self._structure_provenance(record))
            for message in record["validation_messages"]:
                if message.get("severity") in {"WARNING", "ERROR"}:
                    issues.append({**message, "details": {**(message.get("details") if isinstance(message.get("details"), dict) else {}), "structure_id": record["structure_id"]}})

        reactions, reaction_issues, reaction_evidence = self._validate_reactions(
            structures=structures,
            topology=source.get("topology", {}),
            mapping=source.get("mapping", {}),
            semantics=source.get("semantics", {}),
        )
        if self.settings.reaction_ids:
            requested_reactions = set(self.settings.reaction_ids)
            reactions = [item for item in reactions if item["reaction_id"] in requested_reactions]
        issues.extend(reaction_issues)
        provenance.extend(reaction_evidence)
        review_queue = self._review_queue(structures, reactions)
        summary = Counter(item["validation_status"] for item in structures)
        summary.update(item["structure_consistency_status"] for item in reactions)
        if not structures:
            document_status, module_status = "NO_STRUCTURES", ModuleStatus.NO_DATA
        elif any(message.get("code") in {"RDKIT_NOT_CONFIGURED", "RDKIT_TIMEOUT", "RDKIT_RUNNER_FAILED"} for message in issues):
            document_status, module_status = "RDKIT_UNAVAILABLE", ModuleStatus.REVIEW_REQUIRED
        elif review_queue:
            document_status, module_status = "REVIEW_REQUIRED", ModuleStatus.REVIEW_REQUIRED
        else:
            document_status, module_status = "VALIDATION_COMPLETE", ModuleStatus.SUCCESS
        output_paths = {
            "validated_structures": artifact_dir / "validated_structures.json",
            "validated_reactions": artifact_dir / "validated_reactions.json",
            "rdkit_validation_report": artifact_dir / "rdkit_validation_report.json",
            "validation_review_queue": artifact_dir / "validation_review_queue.json",
        }
        outputs = {name: str(path.resolve()) for name, path in output_paths.items()}
        report = {
            "document_id": document_id,
            "validator_version": VALIDATOR_VERSION,
            "rdkit_backend": self.provider.provenance_config(),
            "configuration": {
                "mcs_timeout_seconds": self.settings.mcs_timeout_seconds,
                "minimum_mapped_atom_fraction": self.settings.minimum_mapped_atom_fraction,
                "emit_inchi": self.settings.emit_inchi,
                "reaction_type_rules": self.settings.reaction_type_rules,
            },
            "counts": {
                "structure_count": len(structures),
                "reaction_count": len(reactions),
                "structure_release_connectivity_count": sum(item["release_connectivity"] for item in structures),
                "structure_release_stereo_count": sum(item["release_stereo"] for item in structures),
                "reaction_release_count": sum(item["release_to_graph"] for item in reactions),
                "review_queue_count": len(review_queue),
                "checkpoint_hit_count": cache_hits,
            },
            "status_summary": dict(sorted(summary.items())),
            "document_status": document_status,
            "unreleased_reasons": dict(sorted(Counter(reason for item in review_queue for reason in item.get("reasons", [])).items())),
        }
        bare_common = {"document_id": document_id, "validator_version": VALIDATOR_VERSION}
        atomic_write_json(output_paths["validated_structures"], {**bare_common, "structures": structures})
        atomic_write_json(output_paths["validated_reactions"], {**bare_common, "reactions": reactions})
        atomic_write_json(output_paths["rdkit_validation_report"], report)
        atomic_write_json(output_paths["validation_review_queue"], {**bare_common, "queue": review_queue})
        data = {
            "document_id": document_id,
            "source_resolved_structures_path": str(paths["resolved"]),
            # The frozen public schema deliberately keeps these provenance
            # fields non-null even for a structure-only validation.  Record
            # the absence explicitly instead of emitting an invalid artifact.
            "source_reaction_topology_path": str(paths["topology"]) if "topology" in paths else "unavailable",
            "source_multimodal_mapping_path": str(paths["mapping"]) if "mapping" in paths else "unavailable",
            "source_chemical_semantics_path": str(paths["semantics"]) if "semantics" in paths else "unavailable",
            "source_symbol_definitions_path": str(paths["symbols"]) if "symbols" in paths else None,
            "validator_version": VALIDATOR_VERSION,
            "rdkit_backend": self.provider.provenance_config(),
            "outputs": outputs,
            "validated_structures": structures,
            "validated_reactions": reactions,
            "review_queue": review_queue,
            "status_summary": dict(sorted(summary.items())),
            "document_status": document_status,
        }
        return ModuleExecution(
            status=module_status,
            data=data,
            provenance=provenance,
            issues=issues,
            metrics={
                "structure_count": len(structures),
                "reaction_count": len(reactions),
                "checkpoint_hit_count": cache_hits,
                "review_queue_count": len(review_queue),
            },
        )

    def _validate_structure(self, *, row: dict[str, Any], symbols: list[dict[str, Any]], explicit_metal_mentions: set[str], checkpoint_dir: Path) -> tuple[dict[str, Any], bool]:
        structure_id = str(row["structure_id"])
        segment_id = str(row.get("segment_id") or structure_id)
        fingerprint = sha256_value(
            {
                "validator_version": VALIDATOR_VERSION,
                "row": row,
                "symbols": symbols,
                "explicit_metal_mentions": sorted(explicit_metal_mentions),
                "emit_inchi": self.settings.emit_inchi,
                "backend": self.provider.provenance_config(),
            }
        )
        checkpoint_path = checkpoint_dir / f"{_safe(structure_id)}.json"
        if self.settings.resume and not self.settings.force and checkpoint_path.is_file():
            cached = load_json(checkpoint_path)
            if isinstance(cached, dict) and cached.get("fingerprint") == fingerprint and isinstance(cached.get("record"), dict):
                return cached["record"], True
        selected = row.get("selected_smiles") if isinstance(row.get("selected_smiles"), str) and row["selected_smiles"].strip() else None
        input_gate, gate_messages = self._input_gate(row, selected)
        base = self._structure_base(row, selected, input_gate)
        messages = list(gate_messages)
        if input_gate != "ACCEPTED":
            base.update(
                {
                    "validation_status": "NO_SELECTED_SMILES" if input_gate == "NO_SELECTED_SMILES" else "REVIEW_NOT_COMPLETED",
                    "validation_messages": messages,
                    "provenance": self._structure_provenance_payload(row, symbols, None, fingerprint, False),
                }
            )
            self._write_checkpoint(checkpoint_path, fingerprint, base)
            return base, False
        symbol_messages = self._symbol_messages(symbols)
        messages.extend(symbol_messages)
        result = self.provider.validate_structure({"original_smiles": selected, "emit_inchi": self.settings.emit_inchi})
        if result.status != "SUCCESS":
            messages.append({"code": result.error_code or "RDKIT_VALIDATION_FAILED", "message": result.error_message or "RDKit validation failed.", "severity": "ERROR", "details": {}})
            base.update(
                {
                    "validation_status": "REVIEW_REQUIRED",
                    "validation_messages": messages,
                    "provenance": self._structure_provenance_payload(row, symbols, result.rdkit_version, fingerprint, False),
                }
            )
            self._write_checkpoint(checkpoint_path, fingerprint, base)
            return base, False
        payload = result.payload
        runner_messages = [item for item in payload.get("messages", []) if isinstance(item, dict)]
        messages.extend(runner_messages)
        parse_pass = payload.get("parse_pass") is True
        sanitize_pass = payload.get("sanitize_pass") is True
        component_type = self._component_type(payload, row)
        abnormal_messages = self._abnormal_element_messages(payload, row, explicit_metal_mentions)
        messages.extend(abnormal_messages)
        stereo_status = self._stereo_status(payload, row)
        symbol_blocking = any(item.get("severity") == "ERROR" for item in symbol_messages)
        dummy_atoms = int(payload.get("dummy_atom_count") or 0)
        if not parse_pass:
            validation_status, connectivity = "PARSE_FAILED", "CONNECTIVITY_INVALID"
        elif dummy_atoms or symbol_blocking:
            validation_status, connectivity = "MARKUSH_OR_DUMMY", "CONNECTIVITY_INVALID"
        elif any(item.get("severity") == "ERROR" for item in abnormal_messages):
            validation_status, connectivity = "ABNORMAL_ELEMENT", "CONNECTIVITY_INVALID"
        elif component_type == "METAL_COMPLEX":
            validation_status, connectivity = "METAL_COMPLEX_REVIEW", "CONNECTIVITY_PARTIAL_VALIDATION"
        elif component_type == "UNEXPECTED_FRAGMENTATION":
            validation_status, connectivity = "UNEXPECTED_FRAGMENTATION", "CONNECTIVITY_INVALID"
        elif not sanitize_pass:
            validation_status, connectivity = "SANITIZE_FAILED", "CONNECTIVITY_INVALID"
        else:
            connectivity = "CONNECTIVITY_VALID"
            validation_status = "STRUCTURE_PARTIAL" if stereo_status in {"STEREO_MISSING", "STEREO_CONFLICT", "STEREO_UNRESOLVED", "AXIAL_STEREO_EXTERNAL_EVIDENCE_REQUIRED"} else "STRUCTURE_VALID"
        release_connectivity = connectivity == "CONNECTIVITY_VALID" and validation_status in {"STRUCTURE_VALID", "STRUCTURE_PARTIAL"}
        release_stereo = self._release_stereo(row, stereo_status, release_connectivity)
        base.update(
            {
                "canonical_smiles_isomeric": payload.get("canonical_smiles_isomeric") if isinstance(payload.get("canonical_smiles_isomeric"), str) else None,
                "canonical_smiles_connectivity": payload.get("canonical_smiles_connectivity") if isinstance(payload.get("canonical_smiles_connectivity"), str) else None,
                "molecular_formula": payload.get("molecular_formula") if isinstance(payload.get("molecular_formula"), str) else None,
                "inchi": payload.get("inchi") if isinstance(payload.get("inchi"), str) else None,
                "inchikey": payload.get("inchikey") if isinstance(payload.get("inchikey"), str) else None,
                "formal_charge": payload.get("formal_charge") if isinstance(payload.get("formal_charge"), int) else None,
                "heavy_atom_count": payload.get("heavy_atom_count") if isinstance(payload.get("heavy_atom_count"), int) else None,
                "fragment_count": payload.get("fragment_count") if isinstance(payload.get("fragment_count"), int) else None,
                "element_counts": payload.get("element_counts") if isinstance(payload.get("element_counts"), dict) else {},
                "parse_pass": parse_pass,
                "sanitize_pass": sanitize_pass,
                "sanitize_steps": payload.get("sanitize_steps") if isinstance(payload.get("sanitize_steps"), list) else [],
                "connectivity_status": connectivity,
                "stereo_status": stereo_status,
                "component_type": component_type,
                "validation_status": validation_status,
                "validation_messages": messages,
                "release_connectivity": release_connectivity,
                "release_stereo": release_stereo,
                "release_to_graph": release_connectivity,
                "provenance": self._structure_provenance_payload(row, symbols, result.rdkit_version, fingerprint, False),
            }
        )
        self._write_checkpoint(checkpoint_path, fingerprint, base)
        return base, False

    @staticmethod
    def _write_checkpoint(path: Path, fingerprint: str, record: dict[str, Any]) -> None:
        atomic_write_json(path, {"fingerprint": fingerprint, "record": record})

    @staticmethod
    def _input_gate(row: dict[str, Any], selected: str | None) -> tuple[str, list[dict[str, Any]]]:
        if selected is None:
            return "NO_SELECTED_SMILES", [{"code": "NO_SELECTED_SMILES", "message": "Arbitration did not provide a selected SMILES.", "severity": "WARNING", "details": {}}]
        source = str(row.get("selection_source") or "NONE")
        human = str(row.get("human_review_status") or "NOT_REVIEWED")
        backrender = str(row.get("backrender_review_status") or "NOT_REQUESTED")
        selected_candidate = row.get("selected_candidate_id")
        if source == "DUAL_OCSR" and row.get("release_to_final") is True and isinstance(selected_candidate, str):
            return "ACCEPTED", []
        # Both sources are candidate-equivalent at this point.  Their origin
        # remains in provenance, but each is admitted to the same deterministic
        # RDKit/render -> independent blind-review path.  Neither can release
        # a Reaction Graph record from arbitration alone.
        candidate_equivalent = {
            ("MOLSCRIBE_PRIMARY", "SINGLE_PRIMARY_RDKIT_PARSE_PASS"),
            ("AI_PROPOSED", "AI_VISION_RDKIT_PARSE_PASS"),
            # Hash-bound Generator/Reviewer repairs are still candidate-only
            # at this boundary.  Admitting them here does not release a
            # structure: it merely sends the frozen selected graph through
            # the same RDKit -> backrender -> independent-review path as a
            # MolScribe or AI-vision candidate.  The importer has already
            # verified the request/receipt binding and assigned a concrete
            # selected_candidate_id.
            ("AI_STRUCTURE_GENERATOR", "SINGLE_VALID_CANDIDATE"),
            ("LOCAL_REPAIR", "SINGLE_VALID_CANDIDATE"),
        }
        if (source, str(row.get("comparison_status") or "")) in candidate_equivalent and isinstance(selected_candidate, str):
            return "ACCEPTED", []
        if human == "APPROVED" and isinstance(selected_candidate, str) and (source != "AI_SELECTED" or backrender == "BACKRENDER_REVIEW_PASS"):
            return "ACCEPTED", []
        return "REVIEW_NOT_COMPLETED", [{"code": "REVIEW_NOT_COMPLETED", "message": "Selected structure lacks an eligible formal arbitration/review record.", "severity": "WARNING", "details": {"selection_source": source, "human_review_status": human, "backrender_review_status": backrender}}]

    @staticmethod
    def _structure_base(row: dict[str, Any], selected: str | None, input_gate: str) -> dict[str, Any]:
        return {
            "structure_id": str(row["structure_id"]),
            "segment_id": str(row.get("segment_id") or row["structure_id"]),
            "compound_label": row.get("compound_label") if isinstance(row.get("compound_label"), str) else None,
            "selected_candidate_id": row.get("selected_candidate_id") if isinstance(row.get("selected_candidate_id"), str) else None,
            "original_smiles": selected,
            "source_arbitration_status": row.get("comparison_status") if isinstance(row.get("comparison_status"), str) else None,
            "source_review_status": row.get("human_review_status") if isinstance(row.get("human_review_status"), str) else None,
            "input_gate_status": input_gate,
            "validation_status": "REVIEW_REQUIRED",
            "canonical_smiles_isomeric": None,
            "canonical_smiles_connectivity": None,
            "molecular_formula": None,
            "inchi": None,
            "inchikey": None,
            "formal_charge": None,
            "heavy_atom_count": None,
            "fragment_count": None,
            "element_counts": {},
            "parse_pass": False,
            "sanitize_pass": False,
            "sanitize_steps": [],
            "connectivity_status": "CONNECTIVITY_NOT_EVALUATED",
            "stereo_status": "STEREO_NOT_EVALUATED",
            "component_type": "NOT_EVALUATED",
            "validation_messages": [],
            "release_connectivity": False,
            "release_stereo": False,
            "release_to_graph": False,
            "evidence_refs": _unique_strings(list(row.get("evidence_refs", [])) if isinstance(row.get("evidence_refs"), list) else []) or [f"validation:{row['structure_id']}"],
            "provenance": {},
        }

    @staticmethod
    def _symbol_messages(symbols: list[dict[str, Any]]) -> list[dict[str, Any]]:
        messages: list[dict[str, Any]] = []
        for item in symbols:
            role = str(item.get("role") or "UNKNOWN_SYMBOL")
            status = str(item.get("status") or "UNRESOLVED")
            unresolved_placeholder = role == "R_GROUP_PLACEHOLDER" and (
                status not in _ACCEPTED_SYMBOL_STATUSES or not isinstance(item.get("resolved_smiles"), str)
            )
            if role == "DUMMY_ATOM" or unresolved_placeholder or status in {"DEFINITION_NOT_FOUND", "DEFINITION_CONFLICT", "GEOMETRY_REQUIRED", "UNRESOLVED"}:
                messages.append({"code": "UNRESOLVED_SYMBOL_DEFINITION", "message": "A dummy atom, Markush placeholder, or symbol definition remains unresolved; RDKit did not remove it.", "severity": "ERROR", "details": {"symbol_id": item.get("symbol_id"), "role": role, "status": status}})
        return messages

    @staticmethod
    def _component_type(payload: dict[str, Any], row: dict[str, Any]) -> str:
        components = [item for item in payload.get("components", []) if isinstance(item, dict)]
        charges = [int(item.get("formal_charge") or 0) for item in components]
        if len(components) > 1 and sum(charges) == 0 and any(value > 0 for value in charges) and any(value < 0 for value in charges):
            if any(int(item.get("heavy_atom_count") or 0) <= 1 for item in components):
                return "VALID_SALT"
            return "VALID_ION_PAIR"
        metals = payload.get("metal_elements")
        if isinstance(metals, list) and metals:
            return "METAL_COMPLEX"
        if len(components) <= 1:
            return "SINGLE_COMPONENT"
        # Neutral dot-separated fragments are not presumed valid merely
        # because RDKit can parse them.  A future upstream resolver may carry
        # a public explicit hint from the paper/SI; only then preserve the
        # VALID_MULTICOMPONENT branch without guessing its identity.
        if row.get("component_type_hint") == "VALID_MULTICOMPONENT":
            return "VALID_MULTICOMPONENT"
        return "UNEXPECTED_FRAGMENTATION"

    @staticmethod
    def _abnormal_element_messages(payload: dict[str, Any], row: dict[str, Any], explicit_metal_mentions: set[str]) -> list[dict[str, Any]]:
        counts = payload.get("element_counts") if isinstance(payload.get("element_counts"), dict) else {}
        metals = set(payload.get("metal_elements") if isinstance(payload.get("metal_elements"), list) else [])
        messages: list[dict[str, Any]] = []
        for element in sorted(str(key) for key in counts):
            if element in _NON_METAL_COMMON_ELEMENTS or element in metals:
                continue
            messages.append({"code": "ABNORMAL_ELEMENT_UNEXPLAINED", "message": "Element is outside the normal organic-element set and is not a recognized metal branch.", "severity": "ERROR", "details": {"element": element}})
        if "Pb" in metals:
            if {"pb", "lead"} & explicit_metal_mentions:
                messages.append({"code": "METAL_PB_TEXT_EVIDENCED", "message": "Pb is retained as a text-evidenced metal; metal-complex review remains required.", "severity": "WARNING", "details": {"structure_id": row.get("structure_id")}})
            else:
                messages.append({"code": "ABNORMAL_ELEMENT_PB_POSSIBLE_PH", "message": "Pb is retained as observed but lacks explicit current-paper lead evidence; it is never auto-rewritten to Ph.", "severity": "ERROR", "details": {"structure_id": row.get("structure_id")}})
        return messages

    @staticmethod
    def _stereo_status(payload: dict[str, Any], row: dict[str, Any]) -> str:
        source_stereo = str(row.get("stereo_status") or "NOT_EVALUATED")
        if source_stereo == "CONFLICT":
            return "STEREO_CONFLICT"
        stereo = payload.get("stereo") if isinstance(payload.get("stereo"), dict) else {}
        potential = [item for item in stereo.get("potential", []) if isinstance(item, dict)] if isinstance(stereo.get("potential"), list) else []
        if any("Atrop" in str(item.get("type")) for item in potential):
            return "AXIAL_STEREO_EXTERNAL_EVIDENCE_REQUIRED"
        if not potential:
            return "STEREO_NOT_APPLICABLE"
        # Arbitration can only report that candidate stereo agreement was not
        # established.  It must not turn a graph with no stereogenic feature
        # into a fictitious unresolved-stereo record.  When RDKit finds an
        # actual potential centre/bond, retain the conservative upstream block.
        if source_stereo == "UNRESOLVED":
            return "STEREO_UNRESOLVED"
        if any("Unspecified" in str(item.get("specified")) for item in potential):
            return "STEREO_MISSING"
        if any("Specified" in str(item.get("specified")) for item in potential):
            return "STEREO_VALID"
        return "STEREO_UNRESOLVED"

    @staticmethod
    def _release_stereo(row: dict[str, Any], stereo_status: str, release_connectivity: bool) -> bool:
        if not release_connectivity:
            return False
        if stereo_status == "STEREO_NOT_APPLICABLE":
            return True
        return (
            stereo_status == "STEREO_VALID"
            and row.get("stereo_status") == "MATCH"
            and row.get("backrender_review_status") == "BACKRENDER_REVIEW_PASS"
        )

    def _structure_provenance_payload(self, row: dict[str, Any], symbols: list[dict[str, Any]], rdkit_version: str | None, fingerprint: str, cache_hit: bool) -> dict[str, Any]:
        return {
            "selected_candidate_id": row.get("selected_candidate_id"),
            "selection_source": row.get("selection_source"),
            "source_review_status": row.get("human_review_status"),
            "rdkit_version": rdkit_version,
            "sanitize_mode": "STAGED_NO_REPAIR",
            "emit_inchi": self.settings.emit_inchi,
            "symbol_ids": [item.get("symbol_id") for item in symbols if isinstance(item.get("symbol_id"), str)],
            "validation_fingerprint": fingerprint,
            "checkpoint_hit": cache_hit,
        }

    @staticmethod
    def _structure_provenance(record: dict[str, Any]) -> dict[str, Any]:
        return {
            "evidence_id": f"rdkit-structure-{sha256_value(record['structure_id'])[:16]}",
            "producer": "rdkit_validator",
            "source_type": "ARBITRATION_SELECTED_SMILES",
            "source_ref": record["structure_id"],
            "source_hash": None,
            "page": None,
            "bbox": None,
            "field_paths": ["data.validated_structures"],
            "notes": f"input_gate={record['input_gate_status']}; validation_status={record['validation_status']}",
        }

    def _validate_reactions(self, *, structures: list[dict[str, Any]], topology: dict[str, Any], mapping: dict[str, Any], semantics: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        structure_by_label_role: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for item in structures:
            label = item.get("compound_label")
            if not isinstance(label, str) or not label:
                continue
            # The upstream arbitration record has no independent role proof;
            # map only through public multimodal roles during reaction binding.
            structure_by_label_role[(label.casefold(), "ANY")].append(item)
        mapping_by_object = {str(item["figure_object_id"]): item for item in mapping.get("mappings", []) if isinstance(item, dict) and isinstance(item.get("figure_object_id"), str)}
        provisional_rows = [item for item in mapping.get("provisional_reactions", []) if isinstance(item, dict)]
        text_event_by_topology = {
            str(item["topology_reaction_id"]): item.get("text_event_id")
            for item in provisional_rows
            if isinstance(item, dict) and isinstance(item.get("topology_reaction_id"), str)
        }
        semantic_events = {str(item["event_id"]): item for item in semantics.get("reaction_events", []) if isinstance(item, dict) and isinstance(item.get("event_id"), str)}
        records: list[dict[str, Any]] = []
        issues: list[dict[str, Any]] = []
        provenance: list[dict[str, Any]] = []
        semantic_scenes = [
            item for item in provisional_rows
            if item.get("scene_kind") == "SEMANTIC_SCENE"
            and item.get("status") == "MULTIMODAL_CONFIRMED"
            and isinstance(item.get("provisional_reaction_id"), str)
        ]
        suppressed_topology_ids = {
            str(topology_id)
            for scene in semantic_scenes
            for topology_id in (
                scene.get("visual_topology_evidence", {}).get("diagnostic_topology_reaction_ids", [])
                if isinstance(scene.get("visual_topology_evidence"), dict) else []
            )
            if isinstance(topology_id, str)
        }
        # A formal mapping artifact is the semantic candidate-selection gate.
        # Arrow/topology rows that were not uniquely bound to a
        # TEXT_CONFIRMED event remain diagnostics only; they must not start
        # RDKit reaction validation and therefore cannot appear in Reaction
        # Graph.  Minimal historical test inputs omit ``document_status`` and
        # retain the old read-only compatibility path below.
        formal_mapping = isinstance(mapping.get("document_status"), str)
        confirmed_topology_ids = {
            str(item["topology_reaction_id"])
            for item in provisional_rows
            if item.get("scene_kind") == "TOPOLOGY_ASSISTED"
            and item.get("status") == "MULTIMODAL_CONFIRMED"
            and isinstance(item.get("topology_reaction_id"), str)
            and isinstance(item.get("semantic_role_evidence"), dict)
            and item["semantic_role_evidence"].get("status") == "TEXT_REACTION_ROLE_CONFIRMED"
        }
        topology_rows = [
            item for item in topology.get("figure_reactions", [])
            if isinstance(item, dict) and isinstance(item.get("reaction_id"), str)
            and str(item["reaction_id"]) not in suppressed_topology_ids
            and (not formal_mapping or str(item["reaction_id"]) in confirmed_topology_ids)
        ]
        work_items: list[tuple[str, dict[str, Any], dict[str, Any] | None]] = [
            ("TOPOLOGY_ASSISTED", row, None)
            for row in topology_rows
        ]
        for scene in semantic_scenes:
            reactant_bindings = scene.get("reactant_bindings") if isinstance(scene.get("reactant_bindings"), list) else []
            product_bindings = scene.get("product_bindings") if isinstance(scene.get("product_bindings"), list) else []
            work_items.append((
                "SEMANTIC_SCENE",
                {
                    "reaction_id": scene["provisional_reaction_id"],
                    "reactant_object_ids": [row.get("figure_object_id") for row in reactant_bindings if isinstance(row, dict)],
                    "product_object_ids": [row.get("figure_object_id") for row in product_bindings if isinstance(row, dict)],
                    "evidence_refs": scene.get("provenance_ids", []),
                    "condition_region_ids": [],
                },
                scene,
            ))
        for scene_kind, topology_row, semantic_scene in sorted(work_items, key=lambda item: str(item[1]["reaction_id"])):
            reaction_id = str(topology_row["reaction_id"])
            scene_mapping_by_object = {
                str(row["figure_object_id"]): row
                for row in [
                    *(semantic_scene.get("reactant_bindings", []) if isinstance(semantic_scene, dict) and isinstance(semantic_scene.get("reactant_bindings"), list) else []),
                    *(semantic_scene.get("product_bindings", []) if isinstance(semantic_scene, dict) and isinstance(semantic_scene.get("product_bindings"), list) else []),
                ]
                if isinstance(row, dict) and isinstance(row.get("figure_object_id"), str)
            }
            active_mapping_by_object = scene_mapping_by_object if scene_kind == "SEMANTIC_SCENE" else mapping_by_object
            reactants, reactant_errors = self._bind_role(topology_row.get("reactant_object_ids"), "REACTANT", active_mapping_by_object, structure_by_label_role)
            products, product_errors = self._bind_role(topology_row.get("product_object_ids"), "PRODUCT", active_mapping_by_object, structure_by_label_role)
            text_event_id = semantic_scene.get("text_event_id") if isinstance(semantic_scene, dict) else text_event_by_topology.get(reaction_id)
            event = semantic_events.get(str(text_event_id)) if text_event_id is not None else None
            reaction_type = event.get("reaction_type") if isinstance(event, dict) and isinstance(event.get("reaction_type"), str) else None
            evidence_refs = _unique_strings(
                [*(topology_row.get("evidence_refs", []) if isinstance(topology_row.get("evidence_refs"), list) else []), *(event.get("evidence_refs", []) if isinstance(event, dict) and isinstance(event.get("evidence_refs"), list) else []), *(item_ref for row in [*reactants, *products] for item_ref in row.get("evidence_refs", []))]
            ) or [f"validation-reaction:{reaction_id}"]
            base = {
                "reaction_id": reaction_id,
                "reactant_structure_ids": [item["structure_id"] for item in reactants],
                "product_structure_ids": [item["structure_id"] for item in products],
                "mapped_atom_fraction": None,
                "mcs_atom_count": None,
                "bonds_broken": [],
                "bonds_formed": [],
                "bond_order_changes": [],
                "atoms_added": {},
                "atoms_removed": {},
                "heavy_atom_delta": {},
                "reaction_type": reaction_type,
                "reaction_type_compatibility": "REACTION_TYPE_NOT_AVAILABLE",
                "structure_consistency_status": "REVIEW_REQUIRED",
                "validation_messages": [],
                "release_to_graph": False,
                "evidence_refs": evidence_refs,
                "provenance": {
                    "comparison_method": "RDKit_MCS_BOND_ORDER_AWARE",
                    "mcs_timeout_seconds": self.settings.mcs_timeout_seconds,
                    "topology_reaction_id": reaction_id if scene_kind == "TOPOLOGY_ASSISTED" else None,
                    "text_event_id": text_event_id,
                    "semantic_scene_id": semantic_scene.get("semantic_scene_id") if isinstance(semantic_scene, dict) else None,
                    "participant_role_source": "TEXT_SEMANTIC_SCENE" if scene_kind == "SEMANTIC_SCENE" else "TOPOLOGY_ASSISTED_MAPPING",
                },
            }
            messages: list[dict[str, Any]] = [*reactant_errors, *product_errors]
            if not reactants:
                base.update({"structure_consistency_status": "REACTANT_MISSING", "validation_messages": messages or [{"code": "REACTANT_MISSING", "message": "No released reactant structure could be bound to topology.", "severity": "WARNING", "details": {}}]})
            elif not products:
                base.update({"structure_consistency_status": "PRODUCT_MISSING", "validation_messages": messages or [{"code": "PRODUCT_MISSING", "message": "No released product structure could be bound to topology.", "severity": "WARNING", "details": {}}]})
            elif messages:
                base.update({"structure_consistency_status": "MAPPING_FAILED", "validation_messages": messages})
            else:
                reactant_smiles = ".".join(str(item["canonical_smiles_isomeric"]) for item in reactants)
                product_smiles = ".".join(str(item["canonical_smiles_isomeric"]) for item in products)
                result = self.provider.validate_reaction({"reactant_smiles": reactant_smiles, "product_smiles": product_smiles, "mcs_timeout_seconds": self.settings.mcs_timeout_seconds})
                if result.status != "SUCCESS":
                    base.update({"structure_consistency_status": "MAPPING_FAILED", "validation_messages": [{"code": result.error_code or "MAPPING_FAILED", "message": result.error_message or "RDKit reaction comparison failed.", "severity": "WARNING", "details": {}}]})
                else:
                    payload = result.payload
                    fraction = payload.get("mapped_atom_fraction") if isinstance(payload.get("mapped_atom_fraction"), (int, float)) else None
                    base.update(
                        {
                            "mapped_atom_fraction": float(fraction) if fraction is not None else None,
                            "mcs_atom_count": payload.get("mcs_atom_count") if isinstance(payload.get("mcs_atom_count"), int) else None,
                            "bonds_broken": payload.get("bonds_broken") if isinstance(payload.get("bonds_broken"), list) else [],
                            "bonds_formed": payload.get("bonds_formed") if isinstance(payload.get("bonds_formed"), list) else [],
                            "bond_order_changes": payload.get("bond_order_changes") if isinstance(payload.get("bond_order_changes"), list) else [],
                            "atoms_added": payload.get("atoms_added") if isinstance(payload.get("atoms_added"), dict) else {},
                            "atoms_removed": payload.get("atoms_removed") if isinstance(payload.get("atoms_removed"), dict) else {},
                            "heavy_atom_delta": payload.get("heavy_atom_delta") if isinstance(payload.get("heavy_atom_delta"), dict) else {},
                        }
                    )
                    base["provenance"]["mcs_mapping_ambiguous"] = payload.get("mapping_ambiguous") is True
                    compatibility, compatibility_message = self._reaction_type_compatibility(reaction_type, base)
                    base["reaction_type_compatibility"] = compatibility
                    if compatibility_message is not None:
                        messages.append(compatibility_message)
                    if payload.get("mapping_ambiguous") is True:
                        base["structure_consistency_status"] = "MAPPING_FAILED"
                        messages.append({"code": "MCS_MAPPING_AMBIGUOUS", "message": "RDKit found more than one symmetry-equivalent MCS match; reaction-center mapping is withheld for review.", "severity": "WARNING", "details": {}})
                    elif fraction is None:
                        base["structure_consistency_status"] = "MAPPING_FAILED"
                    elif fraction < self.settings.minimum_mapped_atom_fraction:
                        base["structure_consistency_status"] = "EXCESSIVE_SCAFFOLD_CHANGE"
                        messages.append({"code": "EXCESSIVE_SCAFFOLD_CHANGE", "message": "Mapped heavy-atom fraction is below the configured minimum.", "severity": "WARNING", "details": {"mapped_atom_fraction": fraction, "minimum": self.settings.minimum_mapped_atom_fraction}})
                    elif compatibility == "REACTION_TYPE_INCOMPATIBLE":
                        base["structure_consistency_status"] = "REACTION_STRUCTURE_CONFLICT"
                    else:
                        base["structure_consistency_status"] = "REACTION_STRUCTURE_VALID"
                        base["release_to_graph"] = True
                    base["validation_messages"] = messages
            records.append(base)
            provenance.append(
                {
                    "evidence_id": f"rdkit-reaction-{sha256_value(reaction_id)[:16]}",
                    "producer": "rdkit_validator",
                    "source_type": "TEXT_SEMANTIC_SCENE_AND_RDKIT_MCS" if scene_kind == "SEMANTIC_SCENE" else "TOPOLOGY_MAPPING_AND_RDKIT_MCS",
                    "source_ref": reaction_id,
                    "source_hash": None,
                    "page": None,
                    "bbox": None,
                    "field_paths": ["data.validated_reactions"],
                    "notes": f"scene_kind={scene_kind}; status={base['structure_consistency_status']}; mapped_atom_fraction={base['mapped_atom_fraction']}",
                }
            )
            for message in base["validation_messages"]:
                if message.get("severity") in {"WARNING", "ERROR"}:
                    issues.append({**message, "details": {**(message.get("details") if isinstance(message.get("details"), dict) else {}), "reaction_id": reaction_id}})
        return records, issues, provenance

    @staticmethod
    def _bind_role(object_ids: object, role: str, mappings: dict[str, dict[str, Any]], structures: dict[tuple[str, str], list[dict[str, Any]]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        bound: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        for object_id in [value for value in object_ids if isinstance(value, str)] if isinstance(object_ids, list) else []:
            mapping = mappings.get(object_id)
            if mapping is None or str(mapping.get("reaction_role") or "UNKNOWN") != role:
                errors.append({"code": "ROLE_MAPPING_CONFLICT", "message": "Topology object has no compatible public multimodal role mapping.", "severity": "WARNING", "details": {"figure_object_id": object_id, "expected_role": role}})
                continue
            label = mapping.get("compound_label")
            candidates = structures.get((str(label).casefold(), "ANY"), []) if isinstance(label, str) and label else []
            released = [item for item in candidates if item.get("release_to_graph") is True and isinstance(item.get("canonical_smiles_isomeric"), str)]
            released = [
                item
                for item in released
                if not isinstance(item.get("source_reaction_role"), str)
                or str(item["source_reaction_role"]).upper() in {role, "UNKNOWN"}
            ]
            if len(released) != 1:
                errors.append({"code": "STRUCTURE_BINDING_UNRESOLVED", "message": "Mapping label cannot be bound uniquely to one released structure.", "severity": "WARNING", "details": {"figure_object_id": object_id, "compound_label": label, "candidate_count": len(released)}})
                continue
            bound.append(released[0])
        return bound, errors

    def _reaction_type_compatibility(self, reaction_type: str | None, value: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
        if not reaction_type:
            return "REACTION_TYPE_NOT_AVAILABLE", None
        normalized = reaction_type.casefold()
        changed = value["bond_order_changes"]
        formed = value["bonds_formed"]
        broken = value["bonds_broken"]
        matched_rule = next((rule for key, rule in self.settings.reaction_type_rules.items() if key.casefold() in normalized), None)
        if matched_rule == "require_bond_order_decrease":
            compatible = any(item.get("reactant_bond_type") in {"DOUBLE", "TRIPLE"} and item.get("product_bond_type") in {"SINGLE", "DOUBLE"} for item in changed)
        elif matched_rule == "require_bond_exchange":
            compatible = bool(formed or broken) and not changed
        elif matched_rule == "require_bond_formation":
            compatible = bool(formed)
        elif matched_rule == "require_graph_change":
            compatible = bool(changed or formed or broken)
        else:
            return "REACTION_TYPE_NOT_AVAILABLE", None
        if compatible:
            return "REACTION_TYPE_COMPATIBLE", None
        return "REACTION_TYPE_INCOMPATIBLE", {"code": "REACTION_TYPE_INCOMPATIBLE", "message": "Observed RDKit graph changes are not compatible with the documented reaction-type rule.", "severity": "WARNING", "details": {"reaction_type": reaction_type}}

    @staticmethod
    def _review_queue(structures: list[dict[str, Any]], reactions: list[dict[str, Any]]) -> list[dict[str, Any]]:
        queue: list[dict[str, Any]] = []
        for item in structures:
            if item["release_to_graph"] is not True:
                queue.append({"item_type": "STRUCTURE", "item_id": item["structure_id"], "status": item["validation_status"], "reasons": _unique_strings([message.get("code") for message in item["validation_messages"] if isinstance(message, dict)]) or [item["validation_status"]], "evidence_refs": item["evidence_refs"]})
        for item in reactions:
            if item["release_to_graph"] is not True:
                queue.append({"item_type": "REACTION", "item_id": item["reaction_id"], "status": item["structure_consistency_status"], "reasons": _unique_strings([message.get("code") for message in item["validation_messages"] if isinstance(message, dict)]) or [item["structure_consistency_status"]], "evidence_refs": item["evidence_refs"]})
        return queue
