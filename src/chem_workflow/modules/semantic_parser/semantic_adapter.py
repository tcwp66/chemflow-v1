"""Text-only semantic adapter: public document layout -> chemical semantics.

The implementation is intentionally conservative.  It creates a reaction event
only from an explicit label-level relation in text, never from a structure image,
chemical plausibility, or a model completion.  An optional OpenChemIE command is
an auditable *candidate* side channel and cannot release a field by itself.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from chem_workflow.interfaces.base_module import ModuleExecution
from chem_workflow.io import atomic_write_json, load_json, sha256_file, sha256_value
from chem_workflow.modules.semantic_parser.contract import SemanticParserModule
from chem_workflow.modules.semantic_parser.coreference import CompoundCoreferenceResolver
from chem_workflow.modules.semantic_parser.lexicons import ControlledLexicon, RoleMention
from chem_workflow.modules.semantic_parser.normalizer import ConditionNormalizer, NormalizedMeasurement, compound_labels, display_references
from chem_workflow.modules.semantic_parser.openchemie_adapter import (
    DisabledOpenChemIETextAdapter,
    JsonCommandOpenChemIETextAdapter,
    OpenChemIETextCandidateProvider,
)
from chem_workflow.modules.semantic_parser.relations import ReactionRelationExtractor, TextRelation
from chem_workflow.modules.semantic_parser.retriever import ReactionTextRetriever, RetrievedTextBlock
from chem_workflow.modules.semantic_parser.symbol_definitions import DefinitionExtractor
from chem_workflow.statuses.common import ModuleStatus


@dataclass(frozen=True)
class TextSemanticSettings:
    """Explicit configuration for a standalone text semantics execution."""

    document_layout_path: Path | None = None
    lexicon_path: Path | None = None
    openchemie_command: tuple[str, ...] = ()
    openchemie_timeout_seconds: int = 120


class ChemicalEntityExtractor:
    """Extract literal labels and controlled lexical entities from one text block."""

    def __init__(self, lexicon: ControlledLexicon) -> None:
        self.lexicon = lexicon

    def extract(self, text: str) -> tuple[list[tuple[str, int, int]], dict[str, list[RoleMention]]]:
        return compound_labels(text), self.lexicon.classify_all(text)


class ReactionRoleResolver:
    """Classify observed role tokens without expanding names to structures."""

    _ROLE_FIELDS = {
        "metals": "metal",
        "catalysts": "catalysts",
        "ligands": "ligand",
        "solvents": "solvents",
        "additives": "additives",
        "gases": "gases",
    }
    _ROLE_CUES = {
        "ligands": re.compile(r"\bligand\b", re.I),
        "catalysts": re.compile(r"\bcatalyst\b", re.I),
        "solvents": re.compile(r"\bsolvent\b", re.I),
        "additives": re.compile(r"\b(?:additive|base)\b", re.I),
        "gases": re.compile(r"\b(?:gas|atmosphere)\b", re.I),
    }

    def resolve(self, text: str, mentions: dict[str, list[RoleMention]]) -> tuple[dict[str, list[str]], list[str]]:
        values: dict[str, list[str]] = {field: [] for field in self._ROLE_FIELDS.values()}
        unresolved: list[str] = []
        for lexicon_role, field in self._ROLE_FIELDS.items():
            values[field] = sorted({mention.normalized_label for mention in mentions.get(lexicon_role, [])})

        # The literal label L1/L2 is accepted as a ligand only in an explicit
        # ligand-context sentence/table.  This is a textual role rule, not a
        # chemical identity expansion.
        if self._ROLE_CUES["ligands"].search(text):
            values["ligand"] = sorted({*values["ligand"], *(label for label, _, _ in compound_labels(text) if re.fullmatch(r"L\d{1,3}|L\*", label))})

        for lexicon_role, cue in self._ROLE_CUES.items():
            field = self._ROLE_FIELDS[lexicon_role]
            if cue.search(text) and not values[field]:
                unresolved.append(field)
        return values, sorted(set(unresolved))


@dataclass(frozen=True)
class _ConditionProfile:
    page_number: int
    reading_order_index: int
    evidence_id: str
    block_id: str
    conditions: dict[str, object]
    roles: dict[str, list[str]]


class OpenChemIESemanticParser(SemanticParserModule):
    """Stable phase-3 adapter using only the project public document schema."""

    parser_version = "openchemie-text-adapter-1.1.0"
    _STANDARD_PROFILE = re.compile(r"\b(?:standard|optimized)\s+conditions?\s*[:;]", re.I)
    _USES_STANDARD = re.compile(r"\bunder\s+(?:the\s+)?(?:standard|optimized)\s+conditions?\b", re.I)

    def __init__(self, settings: TextSemanticSettings | None = None) -> None:
        self.settings = settings or TextSemanticSettings()
        self.lexicon = ControlledLexicon(self.settings.lexicon_path)
        self.retriever = ReactionTextRetriever()
        self.entity_extractor = ChemicalEntityExtractor(self.lexicon)
        self.relation_extractor = ReactionRelationExtractor()
        self.role_resolver = ReactionRoleResolver()
        self.normalizer = ConditionNormalizer()
        self.coreference = CompoundCoreferenceResolver()
        self.symbol_definition_extractor = DefinitionExtractor()
        self.candidate_provider: OpenChemIETextCandidateProvider = (
            JsonCommandOpenChemIETextAdapter(self.settings.openchemie_command, self.settings.openchemie_timeout_seconds)
            if self.settings.openchemie_command
            else DisabledOpenChemIETextAdapter()
        )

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
        if not dependency:
            raise ValueError("Semantic parser requires an explicit document_layout.json or document_parser artifact.")
        layout = dependency.get("data")
        if not isinstance(layout, dict):
            raise ValueError("document_parser artifact is missing its public data object.")
        candidate_path = layout.get("layout_json_path")
        if isinstance(candidate_path, str) and Path(candidate_path).is_file():
            return layout, candidate_path, sha256_file(Path(candidate_path))
        return layout, None, sha256_value(layout)

    @staticmethod
    def _validate_public_layout(layout: dict[str, Any]) -> None:
        """Reject malformed upstream JSON instead of returning a fake no-data run."""

        if not isinstance(layout.get("document_id"), str) or not layout["document_id"].strip():
            raise ValueError("document_layout.json is missing a non-empty document_id.")
        pages = layout.get("pages")
        if not isinstance(pages, list) or not pages:
            raise ValueError("document_layout.json must contain one or more pages.")
        for index, page in enumerate(pages):
            if not isinstance(page, dict) or not isinstance(page.get("page_number"), int):
                raise ValueError(f"document_layout.json page {index} is missing page_number.")
            for collection in ("text_blocks", "captions", "table_blocks"):
                if not isinstance(page.get(collection), list):
                    raise ValueError(f"document_layout.json page {page['page_number']} is missing {collection}.")

    @staticmethod
    def _evidence_id(document_id: str, block: RetrievedTextBlock) -> str:
        digest = sha256_value({"document_id": document_id, "block_id": block.block_id, "text": block.text})
        return f"text-evidence-{digest[:16]}"

    @staticmethod
    def _field_confidence(*, evidence_refs: list[str], inherited: bool = False, unresolved: bool = False, conflict: bool = False) -> dict[str, object]:
        if conflict:
            return {"confidence": 0.0, "status": "CONFLICT", "evidence_refs": evidence_refs, "reason": "Multiple explicit products were found for the same reactant label."}
        if unresolved:
            return {"confidence": 0.0, "status": "UNRESOLVED", "evidence_refs": evidence_refs, "reason": "Text does not resolve this field."}
        if inherited:
            return {"confidence": 0.90, "status": "INHERITED_STANDARD_CONDITION", "evidence_refs": evidence_refs, "reason": "Inherited only from an explicit preceding standard-condition profile."}
        if evidence_refs:
            return {"confidence": 0.98, "status": "RULE_CONFIRMED", "evidence_refs": evidence_refs, "reason": "Literal text matched a deterministic rule or controlled lexicon."}
        return {"confidence": 0.0, "status": "NOT_FOUND", "evidence_refs": [], "reason": "No explicit text evidence was found."}

    @staticmethod
    def _measurement_payload(value: NormalizedMeasurement, evidence_id: str) -> dict[str, object]:
        return {
            "label": value.label,
            "value": value.value,
            "unit": value.unit,
            "raw_text": value.raw_text,
            "evidence_refs": [evidence_id],
            "confidence": 0.98,
        }

    def _conditions_payload(self, values: dict[str, object], evidence_id: str) -> dict[str, object]:
        return {
            "temperature_c": values["temperature_c"],
            "pressure_atm": values["pressure_atm"],
            "time_h": values["time_h"],
            "equivalents": [self._measurement_payload(item, evidence_id) for item in values["equivalents"]],
            "mol_percent": [self._measurement_payload(item, evidence_id) for item in values["mol_percent"]],
            "yield_percent": values["yield_percent"],
            "ee_percent": values["ee_percent"],
            "dr": values["dr"],
            "inherited_from": None,
        }

    @staticmethod
    def _empty_conditions() -> dict[str, object]:
        return {
            "temperature_c": None,
            "pressure_atm": None,
            "time_h": None,
            "equivalents": [],
            "mol_percent": [],
            "yield_percent": None,
            "ee_percent": None,
            "dr": None,
            "inherited_from": None,
        }

    @staticmethod
    def _merge_standard_conditions(
        direct: dict[str, object], profile: _ConditionProfile | None, use_standard: bool
    ) -> tuple[dict[str, object], set[str], str | None]:
        result = {key: value for key, value in direct.items()}
        inherited: set[str] = set()
        if not use_standard or profile is None:
            return result, inherited, None
        for key, value in profile.conditions.items():
            direct_value = result[key]
            missing = direct_value is None or (isinstance(direct_value, list) and not direct_value)
            if missing and (value is not None and (not isinstance(value, list) or value)):
                result[key] = value
                inherited.add(key)
        return result, inherited, profile.evidence_id if inherited else None

    @staticmethod
    def _merge_standard_roles(
        direct: dict[str, list[str]], profile: _ConditionProfile | None, use_standard: bool
    ) -> tuple[dict[str, list[str]], set[str]]:
        result = {key: list(value) for key, value in direct.items()}
        inherited: set[str] = set()
        if not use_standard or profile is None:
            return result, inherited
        for field, values in profile.roles.items():
            if not result[field] and values:
                result[field] = list(values)
                inherited.add(field)
        return result, inherited

    @staticmethod
    def _nearest_profile(profiles: list[_ConditionProfile], block: RetrievedTextBlock) -> _ConditionProfile | None:
        candidates = [profile for profile in profiles if profile.page_number == block.page_number and profile.reading_order_index < block.reading_order_index]
        return candidates[-1] if candidates else None

    @staticmethod
    def _relation_sentence(text: str, relation: TextRelation) -> str:
        """Return the one sentence that explicitly contains this relation.

        Roles and reaction types in a neighbouring discussion sentence are not
        evidence for a relation.  When MinerU emits a multi-sentence text block,
        this narrow scope prevents those nearby mentions from leaking in.
        """

        labels = [*relation.reactant_labels, *relation.product_labels]
        if not labels:
            return text
        for sentence in re.split(r"(?<=[.!?])\s+", text):
            if all(re.search(rf"(?<![A-Za-z0-9]){re.escape(label)}(?![A-Za-z0-9])", sentence) for label in labels):
                return sentence
        return text

    def _build_entities_and_registry(
        self,
        *,
        blocks: list[RetrievedTextBlock],
        evidence_by_block: dict[str, str],
    ) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
        entities: dict[tuple[str, str], dict[str, object]] = {}
        registry: dict[str, dict[str, object]] = {}
        for block in blocks:
            evidence_id = evidence_by_block[block.block_id]
            labels, role_mentions = self.entity_extractor.extract(block.text)
            for label, _, _ in labels:
                mention = {"mention_text": label, "source_block_id": block.block_id, "evidence_ref": evidence_id, "confidence": 0.98, "status": "RESOLVED"}
                entity_key = ("COMPOUND_LABEL", label)
                entities.setdefault(entity_key, {"entity_id": f"compound-{label}", "label": label, "normalized_label": label, "entity_type": "COMPOUND_LABEL", "mentions": [], "source_refs": [], "confidence": 0.98, "status": "RESOLVED"})
                entities[entity_key]["mentions"].append(mention)
                entities[entity_key]["source_refs"].append(evidence_id)
                registry.setdefault(label, {"compound_label": label, "mentions": [], "source_blocks": [], "evidence_refs": [], "status": "RESOLVED"})
                registry[label]["mentions"].append(mention)
                registry[label]["source_blocks"].append(block.block_id)
                registry[label]["evidence_refs"].append(evidence_id)
            for role, mentions in role_mentions.items():
                entity_type = {"metals": "METAL", "catalysts": "CATALYST", "ligands": "LIGAND", "solvents": "SOLVENT", "additives": "ADDITIVE", "gases": "GAS", "reaction_types": "REACTION_TYPE"}[role]
                for mention_value in mentions:
                    key = (entity_type, mention_value.normalized_label)
                    mention = {"mention_text": mention_value.matched_text, "source_block_id": block.block_id, "evidence_ref": evidence_id, "confidence": 0.98, "status": "RESOLVED"}
                    entities.setdefault(key, {"entity_id": f"{entity_type.casefold()}-{sha256_value(key)[:12]}", "label": mention_value.normalized_label, "normalized_label": mention_value.normalized_label, "entity_type": entity_type, "mentions": [], "source_refs": [], "confidence": 0.98, "status": "RESOLVED"})
                    entities[key]["mentions"].append(mention)
                    entities[key]["source_refs"].append(evidence_id)
            # Role context can classify literal L1/L2 labels as ligands.  Keep a
            # first-class entity for that textual role even though the controlled
            # lexicon intentionally does not enumerate every paper-specific L#.
            resolved_roles, _ = self.role_resolver.resolve(block.text, role_mentions)
            role_entity_types = {"metal": "METAL", "catalysts": "CATALYST", "ligand": "LIGAND", "solvents": "SOLVENT", "additives": "ADDITIVE", "gases": "GAS"}
            for field, values in resolved_roles.items():
                for value in values:
                    entity_type = role_entity_types[field]
                    key = (entity_type, value)
                    mention = {"mention_text": value, "source_block_id": block.block_id, "evidence_ref": evidence_id, "confidence": 0.98, "status": "RESOLVED"}
                    entities.setdefault(key, {"entity_id": f"{entity_type.casefold()}-{sha256_value(key)[:12]}", "label": value, "normalized_label": value, "entity_type": entity_type, "mentions": [], "source_refs": [], "confidence": 0.98, "status": "RESOLVED"})
                    if not any(existing["source_block_id"] == block.block_id and existing["mention_text"] == value for existing in entities[key]["mentions"]):
                        entities[key]["mentions"].append(mention)
                        entities[key]["source_refs"].append(evidence_id)
        for entity in entities.values():
            entity["source_refs"] = sorted(set(entity["source_refs"]))
        for record in registry.values():
            record["source_blocks"] = sorted(set(record["source_blocks"]))
            record["evidence_refs"] = sorted(set(record["evidence_refs"]))
        return sorted(entities.values(), key=lambda item: str(item["entity_id"])), sorted(registry.values(), key=lambda item: str(item["compound_label"]))

    def execute(self, context, inputs: dict[str, dict[str, Any]]) -> ModuleExecution:
        layout, layout_path, layout_sha256 = self._resolve_layout(inputs)
        self._validate_public_layout(layout)
        document_id = str(layout.get("document_id") or f"document-{layout_sha256[:16]}")
        blocks = self.retriever.retrieve(layout)
        evidence_by_block = {block.block_id: self._evidence_id(document_id, block) for block in blocks}
        evidence_records = [
            {
                "evidence_id": evidence_by_block[block.block_id],
                "source_block_id": block.block_id,
                "page_number": block.page_number,
                "bbox": block.bbox,
                "block_type": block.block_type,
                "source_type": block.source_type,
                "text": block.text,
                "selection_reasons": list(block.selection_reasons),
            }
            for block in blocks
        ]
        provenance = [
            {
                "evidence_id": evidence_by_block[block.block_id],
                "producer": self.stage_id,
                "source_type": "DOCUMENT_LAYOUT_BLOCK",
                "source_ref": f"{layout_path or 'document_parser_artifact'}#{block.block_id}",
                "source_hash": layout_sha256,
                "page": block.page_number,
                "bbox": block.bbox,
                "field_paths": ["data.evidence_records", "data.entities", "data.compound_registry", "data.reaction_events", "data.symbol_definitions"],
                "notes": "Text preserved from public document_layout.json; no private MinerU file was read.",
            }
            for block in blocks
        ]
        entities, registry = self._build_entities_and_registry(blocks=blocks, evidence_by_block=evidence_by_block)
        symbol_definitions = self.symbol_definition_extractor.extract(blocks, evidence_by_block)
        entity_id_by_label = {str(entity["normalized_label"]): str(entity["entity_id"]) for entity in entities if entity["entity_type"] == "COMPOUND_LABEL"}

        candidate_rows: list[dict[str, object]] = []
        candidate_issues: list[dict[str, object]] = []
        candidate_backend: dict[str, object] = {"name": "OpenChemIE", "status": "NOT_CONFIGURED", "invoked_block_count": 0}
        if self.settings.openchemie_command:
            candidate_backend = {"name": "OpenChemIE", "status": "CONFIGURED", "command": list(self.settings.openchemie_command), "invoked_block_count": 0}
            for block in blocks:
                result = self.candidate_provider.extract(block_id=block.block_id, text=block.text)
                candidate_backend["invoked_block_count"] = int(candidate_backend["invoked_block_count"]) + 1
                candidate_backend["status"] = result.status
                candidate_rows.extend(result.candidates)
                candidate_issues.extend(result.issues)

        profiles: list[_ConditionProfile] = []
        for block in blocks:
            if not self._STANDARD_PROFILE.search(block.text):
                continue
            _, role_mentions = self.entity_extractor.extract(block.text)
            roles, _ = self.role_resolver.resolve(block.text, role_mentions)
            values = self.normalizer.extract(block.text)
            if any(value is not None and value != [] for value in values.values()) or any(roles.values()):
                profiles.append(_ConditionProfile(block.page_number, block.reading_order_index, evidence_by_block[block.block_id], block.block_id, values, roles))

        events: list[dict[str, object]] = []
        issues: list[dict[str, object]] = list(candidate_issues)
        latest_product: str | None = None
        latest_reactant: str | None = None
        latest_relation_page: int | None = None
        for block in blocks:
            relations = self.relation_extractor.extract(block.text)
            if not relations:
                continue
            evidence_id = evidence_by_block[block.block_id]
            for relation in relations:
                event_text = self._relation_sentence(block.text, relation)
                _, role_mentions = self.entity_extractor.extract(event_text)
                direct_roles, unresolved_roles = self.role_resolver.resolve(event_text, role_mentions)
                direct_conditions = self.normalizer.extract(event_text)
                use_standard = bool(self._USES_STANDARD.search(event_text))
                profile = self._nearest_profile(profiles, block) if use_standard else None
                merged_conditions, inherited_conditions, inherited_from = self._merge_standard_conditions(direct_conditions, profile, use_standard)
                merged_roles, inherited_roles = self._merge_standard_roles(direct_roles, profile, use_standard)
                # A display reference can appear in the following sentence of
                # the same MinerU text block (for example, "... 20:1 dr.
                # Figure 2.").  Preserve it at block scope; the evidence record
                # still makes that scope explicit for downstream review.
                refs = display_references(block.text)
                reaction_types = sorted({mention.normalized_label for mention in role_mentions.get("reaction_types", [])})
                products = list(relation.product_labels)
                coreference_status = "NOT_APPLICABLE"
                status = "TEXT_CONFIRMED" if relation.reactant_labels and products else "TEXT_PARTIAL"
                event_evidence = [evidence_id]
                if relation.coreference_expected:
                    references = self.coreference.resolve(
                        block.text,
                        latest_product=latest_product if latest_relation_page == block.page_number else None,
                        latest_reactant=latest_reactant if latest_relation_page == block.page_number else None,
                    )
                    resolved = next((reference.resolved_label for reference in references if reference.resolved_label), None)
                    if resolved:
                        products = [resolved]
                        coreference_status = "RESOLVED"
                        status = "TEXT_PARTIAL"
                    else:
                        coreference_status = "COREFERENCE_UNRESOLVED"
                        status = "COREFERENCE_UNRESOLVED"
                        issues.append({"code": "COREFERENCE_UNRESOLVED", "message": f"Could not resolve product coreference in {block.block_id}.", "severity": "WARNING", "details": {"source_block_id": block.block_id}})
                if unresolved_roles and status == "TEXT_CONFIRMED":
                    status = "ROLE_UNRESOLVED"
                    issues.append({"code": "ROLE_UNRESOLVED", "message": f"Text contains an unresolved role cue in {block.block_id}.", "severity": "WARNING", "details": {"fields": unresolved_roles}})
                if inherited_from:
                    event_evidence.append(inherited_from)
                conditions = self._conditions_payload(merged_conditions, evidence_id)
                conditions["inherited_from"] = inherited_from
                field_confidences: dict[str, dict[str, object]] = {
                    "reactant_labels": self._field_confidence(evidence_refs=[evidence_id]),
                    "product_labels": self._field_confidence(evidence_refs=[evidence_id], unresolved=status == "COREFERENCE_UNRESOLVED"),
                    "reaction_type": self._field_confidence(evidence_refs=[evidence_id] if reaction_types else []),
                }
                for field in ("metal", "catalysts", "ligand", "solvents", "additives", "gases"):
                    field_confidences[field] = self._field_confidence(evidence_refs=[inherited_from] if field in inherited_roles and inherited_from else ([evidence_id] if merged_roles[field] else []), inherited=field in inherited_roles)
                for field in ("temperature_c", "pressure_atm", "time_h", "equivalents", "mol_percent", "yield_percent", "ee_percent", "dr"):
                    is_inherited = field in inherited_conditions
                    has_value = merged_conditions[field] is not None and merged_conditions[field] != []
                    field_confidences[f"conditions.{field}"] = self._field_confidence(evidence_refs=[inherited_from] if is_inherited and inherited_from else ([evidence_id] if has_value else []), inherited=is_inherited)
                event = {
                    "event_id": f"text-rxn-{len(events) + 1:03d}",
                    "source_blocks": [block.block_id] + ([profile.block_id] if inherited_from and profile else []),
                    "reactant_labels": list(relation.reactant_labels),
                    "product_labels": products,
                    "reaction_type": reaction_types[0] if len(reaction_types) == 1 else None,
                    "metal": merged_roles["metal"],
                    "catalysts": merged_roles["catalysts"],
                    "ligand": merged_roles["ligand"],
                    "solvents": merged_roles["solvents"],
                    "additives": merged_roles["additives"],
                    "gases": merged_roles["gases"],
                    "conditions": conditions,
                    "figure_refs": list(refs.figures),
                    "table_refs": list(refs.tables),
                    "entry_refs": list(refs.entries),
                    "field_confidences": field_confidences,
                    "evidence_refs": event_evidence,
                    "coreference_status": coreference_status,
                    "status": status,
                }
                events.append(event)
                if relation.reactant_labels:
                    latest_reactant = relation.reactant_labels[-1]
                if products:
                    latest_product = products[-1]
                latest_relation_page = block.page_number

        # Conflicting literal relations are not silently merged.  The graph stage
        # will see the status and must not promote them to a validated edge.
        product_sets: dict[tuple[str, ...], set[tuple[str, ...]]] = defaultdict(set)
        for event in events:
            if event["reactant_labels"] and event["product_labels"]:
                product_sets[tuple(event["reactant_labels"])].add(tuple(event["product_labels"]))
        for reactants, products in product_sets.items():
            if len(products) < 2:
                continue
            for event in events:
                if tuple(event["reactant_labels"]) == reactants:
                    event["status"] = "TEXT_RELATION_CONFLICT"
                    event["field_confidences"]["product_labels"] = self._field_confidence(evidence_refs=list(event["evidence_refs"]), conflict=True)
            issues.append({"code": "TEXT_RELATION_CONFLICT", "message": f"Conflicting explicit product labels for reactant(s): {', '.join(reactants)}.", "severity": "WARNING", "details": {"reactant_labels": list(reactants), "product_sets": [list(item) for item in sorted(products)]}})

        text_reactions = [
            {
                "mention_id": event["event_id"],
                "reactant_entity_ids": [entity_id_by_label[label] for label in event["reactant_labels"] if label in entity_id_by_label],
                "product_entity_ids": [entity_id_by_label[label] for label in event["product_labels"] if label in entity_id_by_label],
                "conditions": event["conditions"],
                "confidence": float(event["field_confidences"]["product_labels"]["confidence"]),
                "source_refs": list(event["evidence_refs"]),
            }
            for event in events
        ]
        status_summary = Counter(str(event["status"]) for event in events)
        if not events:
            document_status = "NO_REACTION_EVIDENCE"
            status_summary[document_status] = 1
            module_status = ModuleStatus.NO_DATA
        elif status_summary["TEXT_RELATION_CONFLICT"]:
            document_status, module_status = "TEXT_RELATION_CONFLICT", ModuleStatus.REVIEW_REQUIRED
        elif status_summary["COREFERENCE_UNRESOLVED"]:
            document_status, module_status = "COREFERENCE_UNRESOLVED", ModuleStatus.REVIEW_REQUIRED
        elif status_summary["ROLE_UNRESOLVED"]:
            document_status, module_status = "ROLE_UNRESOLVED", ModuleStatus.REVIEW_REQUIRED
        elif status_summary["TEXT_PARTIAL"]:
            document_status, module_status = "TEXT_PARTIAL", ModuleStatus.REVIEW_REQUIRED
        else:
            document_status, module_status = "TEXT_CONFIRMED", ModuleStatus.SUCCESS

        # A configured candidate backend is optional for release, but an
        # explicit backend failure must remain visible at the stage boundary.
        if candidate_issues and module_status == ModuleStatus.SUCCESS:
            module_status = ModuleStatus.REVIEW_REQUIRED

        output_path = context.artifact_dir / self.stage_id / "chemical_semantics.json"
        data: dict[str, object] = {
            "document_id": document_id,
            "source_layout_path": layout_path,
            "source_layout_sha256": layout_sha256,
            "semantic_output_path": str(output_path),
            "parser_version": self.parser_version,
            "candidate_backend": candidate_backend,
            "retrieved_blocks": [block.block_id for block in blocks],
            "evidence_records": evidence_records,
            "entities": entities,
            "compound_registry": registry,
            "reaction_events": events,
            "text_reactions": text_reactions,
            "symbol_definitions": symbol_definitions,
            "status_summary": dict(sorted(status_summary.items())),
            "document_status": document_status,
            "model_candidates": candidate_rows,
        }
        context.prepare()
        atomic_write_json(output_path, data)
        return ModuleExecution(
            status=module_status,
            data=data,
            provenance=provenance,
            issues=issues,
            metrics={
                "retrieved_block_count": len(blocks),
                "evidence_record_count": len(evidence_records),
                "entity_count": len(entities),
                "compound_registry_count": len(registry),
                "reaction_event_count": len(events),
                "candidate_count": len(candidate_rows),
                "symbol_definition_count": len(symbol_definitions),
            },
        )
