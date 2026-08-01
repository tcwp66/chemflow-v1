"""Text-only semantic adapter: public document layout -> chemical semantics.

The implementation is intentionally conservative.  It creates a reaction event
only from an explicit label-level relation in text, never from a structure image,
chemical plausibility, or a model completion.  An optional OpenChemIE command is
an auditable *candidate* side channel and cannot release a field by itself.
"""

from __future__ import annotations

import re
import hashlib
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from chem_workflow.interfaces.base_module import ModuleExecution
from chem_workflow.io import atomic_write_json, load_json, sha256_file, sha256_value
from chem_workflow.modules.semantic_parser.contract import SemanticParserModule
from chem_workflow.modules.semantic_parser.condition_evidence import ConditionEvidenceResolver
from chem_workflow.modules.semantic_parser.coreference import CompoundCoreferenceResolver
from chem_workflow.modules.semantic_parser.lexicons import ControlledLexicon, RoleMention
from chem_workflow.modules.semantic_parser.normalizer import (
    ConditionNormalizer,
    NormalizedMeasurement,
    compound_labels,
    display_references,
    sentence_spans,
)
from chem_workflow.modules.semantic_parser.openchemie_adapter import (
    DisabledOpenChemIETextAdapter,
    JsonCommandOpenChemIETextAdapter,
    OpenChemIETextCandidateProvider,
    PersistentJsonOpenChemIETextAdapter,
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
    openchemie_worker_command: tuple[str, ...] = ()
    openchemie_startup_timeout_seconds: int = 360
    openchemie_inference_timeout_seconds: int = 60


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
            values["ligand"] = sorted({
                *values["ligand"],
                *(label.upper() for label, _, _ in compound_labels(text) if re.fullmatch(r"L\d{1,3}|L\*", label, flags=re.IGNORECASE)),
            })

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

    parser_version = "openchemie-text-adapter-1.8.0"
    _STANDARD_PROFILE = re.compile(r"\b(?:standard|optimized)\s+conditions?\s*[:;]", re.I)
    _USES_STANDARD = re.compile(r"\bunder\s+(?:the\s+)?(?:standard|optimized)\s+conditions?\b", re.I)
    _CONDITION_TEMPLATE_CUE = re.compile(r"\b(?:reaction\s+)?conditions?\s*:", re.I)
    _SCOPE_CUE = re.compile(r"\b(?:substrate\s+scope|a\s+series\s+of|scope)\b", re.I)
    _SOURCE_SERIES = re.compile(r"\b(?:substrates?|benzophenones?)\s+(?P<series>\d{1,3})\b", re.I)
    _CONTEXT_LABEL = r"\d{1,3}\s*[a-z]{1,3}"
    # These two patterns deliberately require an explicit *substrate* clause.
    # They are used only to complete a labelled reaction event which already
    # has an independently literal outcome (for example ``2a ... afforded
    # 3a``).  They never turn an isolated compound mention into a reaction.
    _MODEL_SUBSTRATE_LABEL = re.compile(
        rf"\b(?:using|use[sd]?)\b(?:(?![.;]).){{0,320}}?\(\s*(?P<label>{_CONTEXT_LABEL})\s*\)(?:(?![.;]).){{0,120}}?\bas\s+(?:the\s+)?model\s+substrate\b",
        re.I,
    )
    _REACTIVITY_SUBSTRATE_LABEL = re.compile(
        rf"\b(?:reactivity|reaction)\s+of\b(?:(?![.;]).){{0,320}}?\(\s*(?P<label>{_CONTEXT_LABEL})\s*\)(?:(?![.;]).){{0,140}}?\bwith\b",
        re.I,
    )
    _SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")
    _DISPLAY_REFERENCE_TOKEN = re.compile(r"\b(?:Scheme|Figure|Fig\.?|Table)\s*\d+[A-Za-z]?\b", re.I)
    _ENTRY_REFERENCE_TOKEN = re.compile(r"\bentr(?:y|ies)\s*\d+(?:[-\u2013\d]+)?\b", re.I)
    # These patterns are outcome observations, not reaction-construction
    # rules.  They operate only after a fully explicit model reaction exists.
    _SCREENING_OUTCOME_RULES = (
        ("REACTION_SUPPRESSED", re.compile(r"\b(?:completely\s+)?suppressed\s+(?:the\s+)?reaction\b", re.I)),
        ("SIMILAR_REACTIVITY", re.compile(r"\bdelivered\s+similar\s+reactivity\b", re.I)),
        ("DECREASED_YIELD_AND_SELECTIVITY", re.compile(r"\bresulted\s+in\s+decreased\s+yield\s+and\s+selectivity\b", re.I)),
        ("REACTIVE_HIGH_SELECTIVITY", re.compile(r"\bexhibited\s+reactivity\s+with\s+high\s+(?:enantio)?selectivity\b", re.I)),
    )
    _FLUORIDE_ANION_DESCRIPTOR = re.compile(
        r"\biodonium\s+salts?\s+with\s+fluoride-containing\s+anions?\b",
        re.I,
    )
    _H2_CONDITION = re.compile(r"(?<![A-Za-z0-9])H(?:\s*<sub>\s*2\s*</sub>|2)?\s*\(\s*\d+(?:\.\d+)?\s*atm\s*\)", re.I)
    _METAL_SOURCE = re.compile(r"\[[^\]\n]{1,320}\]")

    def __init__(self, settings: TextSemanticSettings | None = None) -> None:
        self.settings = settings or TextSemanticSettings()
        self.lexicon = ControlledLexicon(self.settings.lexicon_path)
        self.retriever = ReactionTextRetriever()
        self.entity_extractor = ChemicalEntityExtractor(self.lexicon)
        self.relation_extractor = ReactionRelationExtractor()
        self.role_resolver = ReactionRoleResolver()
        self.normalizer = ConditionNormalizer()
        self.condition_evidence_resolver = ConditionEvidenceResolver()
        self.coreference = CompoundCoreferenceResolver()
        self.symbol_definition_extractor = DefinitionExtractor()
        self.candidate_provider: OpenChemIETextCandidateProvider = (
            PersistentJsonOpenChemIETextAdapter(
                self.settings.openchemie_worker_command,
                startup_timeout_seconds=self.settings.openchemie_startup_timeout_seconds,
                inference_timeout_seconds=self.settings.openchemie_inference_timeout_seconds,
            )
            if self.settings.openchemie_worker_command
            else JsonCommandOpenChemIETextAdapter(self.settings.openchemie_command, self.settings.openchemie_timeout_seconds)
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
    def _caption_group_members(layout: dict[str, Any]) -> dict[str, tuple[str, ...]]:
        """Read only a normalizer-recorded multi-block Scheme association."""

        groups: dict[str, tuple[str, ...]] = {}
        for page in layout.get("pages", []):
            if not isinstance(page, dict):
                continue
            for caption in page.get("captions", []):
                if not isinstance(caption, dict):
                    continue
                block_id = caption.get("block_id")
                members = caption.get("associated_block_ids")
                if (
                    isinstance(block_id, str)
                    and caption.get("association_method") == "SCHEME_GROUP_SPATIAL"
                    and isinstance(members, list)
                    and len(members) >= 2
                    and all(isinstance(member, str) for member in members)
                ):
                    groups[block_id] = tuple(members)
        return groups

    @staticmethod
    def _evidence_id(document_id: str, block: RetrievedTextBlock) -> str:
        digest = sha256_value({"document_id": document_id, "block_id": block.block_id, "text": OpenChemIESemanticParser._rule_text(block)})
        return f"text-evidence-{digest[:16]}"

    @staticmethod
    def _rule_text(block: RetrievedTextBlock) -> str:
        return block.rule_text if isinstance(block.rule_text, str) else block.text

    @staticmethod
    def _utf8_sha256(value: str) -> str:
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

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
            "substrate_catalyst_ratio": values.get("substrate_catalyst_ratio"),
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
            "substrate_catalyst_ratio": None,
        }

    def _condition_values(self, text: str) -> dict[str, object]:
        """Provide one stable condition-field shape to every semantic path."""
        values = dict(self.normalizer.extract(text))
        values["substrate_catalyst_ratio"] = None
        return values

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
    def _caption_figure_evidence(
        *,
        block: RetrievedTextBlock,
        reactant_labels: list[str],
        captions: list[RetrievedTextBlock],
        evidence_by_block: dict[str, str],
        caption_group_members: dict[str, tuple[str, ...]],
    ) -> tuple[list[str], list[str]]:
        """Link prose to a caption only through a unique shared source ID.

        A prose sentence may describe a panel transformation without repeating
        ``Scheme 2``.  The ordinary bridge requires a same-page caption that
        literally contains the reactant label.  A narrower bridge is permitted
        when the document normalizer already recorded one multi-block Scheme
        group: this preserves the unique printed Scheme source when MinerU
        split the artwork.  It neither reads an arrow nor creates an unprinted
        product; multiple caption candidates deliberately remain unresolved.
        """

        expected = {str(label).casefold() for label in reactant_labels if isinstance(label, str) and label}
        if not expected:
            return [], []
        literal_candidates: set[tuple[str, str]] = set()
        grouped_candidates: set[tuple[str, str]] = set()
        for caption in captions:
            if caption.page_number != block.page_number:
                continue
            refs = display_references(OpenChemIESemanticParser._rule_text(caption)).figures
            caption_labels = {
                label.casefold()
                for label, _start, _end in compound_labels(OpenChemIESemanticParser._rule_text(caption))
            }
            if len(refs) == 1 and expected.intersection(caption_labels):
                literal_candidates.add((refs[0], evidence_by_block[caption.block_id]))
            if len(refs) == 1 and caption.block_id in caption_group_members:
                grouped_candidates.add((refs[0], evidence_by_block[caption.block_id]))
        if len(literal_candidates) == 1:
            reference, evidence = next(iter(literal_candidates))
            return [reference], [evidence]
        if literal_candidates or len(grouped_candidates) != 1:
            return [], []
        reference, evidence = next(iter(grouped_candidates))
        return [reference], [evidence]

    @staticmethod
    def _canonical_context_label(value: str) -> str:
        """Normalize only the typography of an observed compound label."""

        return re.sub(r"\s+", "", value).casefold()

    @classmethod
    def _explicit_substrate_context_labels(cls, text: str) -> list[str]:
        """Return labels named as a substrate in a literal text clause.

        The output is intentionally narrow: a label must be inside an
        explicit ``reactivity/reaction of ... (1a) with ...`` or ``using ...
        (1a) as model substrate`` construction.  This lets the document-wide
        semantic layer retain a substrate role that a local outcome sentence
        omits, without guessing from a nearby compound number or an arrow.
        """

        return list(
            dict.fromkeys(
                cls._canonical_context_label(match.group("label"))
                for pattern in (cls._MODEL_SUBSTRATE_LABEL, cls._REACTIVITY_SUBSTRATE_LABEL)
                for match in pattern.finditer(text)
            )
        )

    def _enrich_global_reaction_roles(
        self,
        *,
        events: list[dict[str, object]],
        blocks: list[RetrievedTextBlock],
        evidence_by_block: dict[str, str],
    ) -> int:
        """Build the article-shared reaction contract from complementary text.

        A reaction outcome frequently names only the variable reagent and its
        product (``2a ... afforded 3a``), while the substrate is introduced in
        an earlier model-substrate clause.  The former implementation kept the
        nearest label only and therefore lost an explicitly stated reactant.

        Here a previously confirmed outcome may be enriched only when a
        literal substrate clause exists in the same source block, or in a
        same-page companion block that repeats every already-confirmed
        reactant.  The resulting *same reaction event* is the public global
        contract consumed by topology, mapping, OCSR targeting, and Graph; it
        contains no image inference, no arrow-derived role, and no SMILES.
        """

        block_by_id = {block.block_id: block for block in blocks}
        updated = 0
        for event in events:
            if (
                event.get("status") != "TEXT_CONFIRMED"
                or not isinstance(event.get("product_labels"), list)
                or not event["product_labels"]
                or not isinstance(event.get("reactant_labels"), list)
                or not event["reactant_labels"]
            ):
                continue
            current_reactants = [str(value).casefold() for value in event["reactant_labels"] if isinstance(value, str) and value]
            products = {str(value).casefold() for value in event["product_labels"] if isinstance(value, str) and value}
            source_blocks = [block_by_id[block_id] for block_id in event.get("source_blocks", []) if isinstance(block_id, str) and block_id in block_by_id]
            if not source_blocks:
                continue

            candidates: list[tuple[RetrievedTextBlock, str]] = []
            for source in source_blocks:
                for label in self._explicit_substrate_context_labels(self._rule_text(source)):
                    candidates.append((source, label))
                # A companion statement is admissible only when it repeats
                # all already-confirmed reactants.  This makes the
                # cross-block bridge a textual co-reference rule rather than
                # a spatial-neighbour or chemistry-plausibility inference.
                for companion in blocks:
                    if companion.page_number != source.page_number or companion.block_id == source.block_id:
                        continue
                    companion_text = self._rule_text(companion)
                    observed = {self._canonical_context_label(label) for label, _start, _end in compound_labels(companion_text)}
                    if set(current_reactants).issubset(observed):
                        for label in self._explicit_substrate_context_labels(companion_text):
                            candidates.append((companion, label))

            new_labels = {
                label
                for _block, label in candidates
                if label not in set(current_reactants) and label not in products
            }
            # More than one possible substrate means the global contract is
            # not unique.  Retain the original event and surface no guessed
            # additional role.
            if len(new_labels) != 1:
                continue
            substrate_label = next(iter(new_labels))
            support_blocks = [block for block, label in candidates if label == substrate_label]
            support_evidence = [evidence_by_block[block.block_id] for block in support_blocks]
            evidence_refs = list(dict.fromkeys([
                *(value for value in event.get("evidence_refs", []) if isinstance(value, str) and value),
                *support_evidence,
            ]))
            event["reactant_labels"] = [substrate_label, *current_reactants]
            event["source_blocks"] = list(dict.fromkeys([
                *(value for value in event.get("source_blocks", []) if isinstance(value, str) and value),
                *(block.block_id for block in support_blocks),
            ]))
            event["evidence_refs"] = evidence_refs
            confidences = event.get("field_confidences")
            if isinstance(confidences, dict):
                confidences["reactant_labels"] = self._field_confidence(evidence_refs=evidence_refs)
            refs_from_support = [display_references(self._rule_text(block)) for block in support_blocks]
            event["table_refs"] = list(dict.fromkeys([
                *(value for value in event.get("table_refs", []) if isinstance(value, str) and value),
                *(reference for refs in refs_from_support for reference in refs.tables),
            ]))
            event["entry_refs"] = list(dict.fromkeys([
                *(value for value in event.get("entry_refs", []) if isinstance(value, str) and value),
                *(reference for refs in refs_from_support for reference in refs.entries),
            ]))

            # Reaction type may be stated in the model-substrate / condition
            # paragraph rather than in the short outcome clause.  Use it only
            # when the direct substrate-context evidence has one literal
            # lexicon term.  A broader outcome paragraph can legitimately
            # mention a failed reduction/control in addition to the intended
            # transformation, so it is only a fallback.
            model_substrate_blocks = [
                block for block in support_blocks
                if self._MODEL_SUBSTRATE_LABEL.search(self._rule_text(block))
            ]
            preferred_type_blocks = model_substrate_blocks or support_blocks
            support_role_types = {
                mention.normalized_label
                for block in preferred_type_blocks
                for mention in self.entity_extractor.extract(self._rule_text(block))[1].get("reaction_types", [])
            }
            all_role_types = {
                mention.normalized_label
                for block in [*source_blocks, *support_blocks]
                for mention in self.entity_extractor.extract(self._rule_text(block))[1].get("reaction_types", [])
            }
            role_types = support_role_types if len(support_role_types) == 1 else all_role_types
            if event.get("reaction_type") is None and len(role_types) == 1:
                event["reaction_type"] = next(iter(role_types))
                if isinstance(confidences, dict):
                    confidences["reaction_type"] = self._field_confidence(evidence_refs=evidence_refs)
            updated += 1
        return updated

    @classmethod
    def _screening_outcome_status(cls, sentence: str) -> str | None:
        """Return an explicit experiment outcome, never a chemical guess."""

        for status, pattern in cls._SCREENING_OUTCOME_RULES:
            if pattern.search(sentence):
                return status
        return None

    @staticmethod
    def _screening_variant_axis(sentence: str) -> str:
        lowered = sentence.casefold()
        if any(token in lowered for token in ("counter anion", "counteranion", "anion", "triflate", "chloride", "tetrafluoroborate", "hexafluorophosphate")):
            return "COUNTERION"
        if "dummy ligand" in lowered:
            return "DUMMY_LIGAND"
        if "iodonium salt" in lowered or "reagent" in lowered:
            return "OTHER_REAGENT_VARIANT"
        return "UNSPECIFIED"

    @staticmethod
    def _deduplicated_strings(values: list[object]) -> list[str]:
        return list(dict.fromkeys(value for value in values if isinstance(value, str) and value))

    def _build_screening_reaction_semantics(
        self,
        *,
        events: list[dict[str, object]],
        blocks: list[RetrievedTextBlock],
        evidence_by_block: dict[str, str],
    ) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
        """Create non-releasing semantic links for a model-reaction screen.

        A paper commonly gives one successful model event, then reports what
        changes when its reagent is replaced (for example ``2b`` or ``2f``).
        The latter sentences often do not redraw or name the product.  They
        are retained as experiment variants of the unique, text-confirmed
        model event rather than being promoted to successful reaction events.

        No spatial proximity, arrow direction, structure identity, or chemical
        plausibility is used here.  A family is created only when the existing
        public reaction event has exactly one explicit model substrate, one
        other labelled reagent, and one labelled target product.
        """

        block_by_id = {block.block_id: block for block in blocks}
        families: list[dict[str, object]] = []
        variants: list[dict[str, object]] = []
        emitted_variant_keys: set[tuple[str, str, str, str]] = set()

        for event in events:
            if event.get("status") != "TEXT_CONFIRMED":
                continue
            reactants = self._deduplicated_strings(list(event.get("reactant_labels", [])))
            products = self._deduplicated_strings(list(event.get("product_labels", [])))
            source_blocks = [
                block_by_id[block_id]
                for block_id in event.get("source_blocks", [])
                if isinstance(block_id, str) and block_id in block_by_id
            ]
            if len(reactants) < 2 or len(products) != 1 or not source_blocks:
                continue

            model_labels = self._deduplicated_strings([
                label
                for block in source_blocks
                for label in self._explicit_substrate_context_labels(self._rule_text(block))
                if label in reactants
            ])
            if len(model_labels) != 1:
                continue
            base_reagents = [label for label in reactants if label not in set(model_labels)]
            if len(base_reagents) != 1:
                continue

            model_label = model_labels[0]
            base_reagent = base_reagents[0]
            target_product = products[0]
            family_id = f"reaction-family-{sha256_value({'event_id': event.get('event_id'), 'model': model_label, 'base_reagent': base_reagent, 'target': target_product})[:16]}"
            family = {
                "reaction_family_id": family_id,
                "object_type": "TEXT_REACTION_FAMILY",
                "base_event_id": str(event["event_id"]),
                "model_reactant_labels": [model_label],
                "base_reagent_label": base_reagent,
                "target_product_label": target_product,
                "reaction_type": event.get("reaction_type"),
                "figure_refs": self._deduplicated_strings(list(event.get("figure_refs", []))),
                "table_refs": self._deduplicated_strings(list(event.get("table_refs", []))),
                "evidence_refs": self._deduplicated_strings(list(event.get("evidence_refs", []))),
                "status": "REACTION_FAMILY_CONFIRMED",
                "release_to_graph": False,
                "release_to_csv": False,
            }
            families.append(family)

            excluded_labels = {model_label, base_reagent, target_product}
            for block in source_blocks:
                block_evidence = evidence_by_block[block.block_id]
                for sentence in self._SENTENCE_SPLIT.split(self._rule_text(block)):
                    sentence = sentence.strip()
                    if not sentence:
                        continue
                    outcome_status = self._screening_outcome_status(sentence)
                    if outcome_status is None:
                        continue
                    observed_labels = self._deduplicated_strings([
                        self._canonical_context_label(label)
                        for label, _start, _end in compound_labels(sentence)
                        if self._canonical_context_label(label) not in excluded_labels
                    ])
                    descriptor_match = self._FLUORIDE_ANION_DESCRIPTOR.search(sentence)
                    descriptor = descriptor_match.group(0) if descriptor_match else None
                    candidate_variants: list[tuple[str | None, str | None, str]] = [
                        (label, None, "VARIANT_SEMANTICS_CONFIRMED") for label in observed_labels
                    ]
                    if not candidate_variants and descriptor:
                        # The text identifies the anion class but does not bind
                        # it to a printed reagent label (for example a 2d
                        # structure in the Table).  Preserve that gap for the
                        # later visual label-binding stage; do not invent 2d.
                        candidate_variants.append((None, descriptor, "VARIANT_LABEL_UNRESOLVED"))
                    if not candidate_variants:
                        continue

                    refs = display_references(sentence)
                    for variant_label, variant_descriptor, status in candidate_variants:
                        variant_identity = variant_label or variant_descriptor or "unresolved"
                        dedupe_key = (family_id, variant_identity, outcome_status, block.block_id)
                        if dedupe_key in emitted_variant_keys:
                            continue
                        emitted_variant_keys.add(dedupe_key)
                        variant_id = f"screening-variant-{sha256_value({'family_id': family_id, 'variant': variant_identity, 'outcome': outcome_status, 'block_id': block.block_id})[:16]}"
                        variants.append(
                            {
                                "variant_id": variant_id,
                                "object_type": "SCREENING_REACTION_VARIANT",
                                "reaction_family_id": family_id,
                                "base_event_id": str(event["event_id"]),
                                "model_reactant_labels": [model_label],
                                "base_reagent_label": base_reagent,
                                "variant_reagent_label": variant_label,
                                "variant_descriptor": variant_descriptor,
                                "target_product_label": target_product,
                                "product_relation": "MODEL_TARGET_INHERITED_NOT_OBSERVED",
                                "variant_axis": self._screening_variant_axis(sentence),
                                "outcome_status": outcome_status,
                                "outcome_text": sentence,
                                "source_blocks": [block.block_id],
                                "figure_refs": self._deduplicated_strings([*family["figure_refs"], *refs.figures]),
                                "table_refs": self._deduplicated_strings([*family["table_refs"], *refs.tables]),
                                "entry_refs": self._deduplicated_strings(list(refs.entries)),
                                "evidence_refs": self._deduplicated_strings([*family["evidence_refs"], block_evidence]),
                                "status": status,
                                "release_to_graph": False,
                                "release_to_csv": False,
                            }
                        )
        return families, variants

    @staticmethod
    def _relation_sentence(text: str, relation: TextRelation) -> str:
        """Return the one sentence that explicitly contains this relation.

        Roles and reaction types in a neighbouring discussion sentence are not
        evidence for a relation.  When MinerU emits a multi-sentence text block,
        this narrow scope prevents those nearby mentions from leaking in.
        """

        if relation.evidence_spans:
            fragments = [
                text[start:end].strip()
                for start, end in relation.evidence_spans
                if isinstance(start, int)
                and not isinstance(start, bool)
                and isinstance(end, int)
                and not isinstance(end, bool)
                and 0 <= start < end <= len(text)
            ]
            if fragments:
                return " ".join(fragment for fragment in fragments if fragment)
        if isinstance(relation.evidence_text, str) and relation.evidence_text.strip():
            return relation.evidence_text.strip()
        labels = [*relation.reactant_labels, *relation.product_labels]
        if not labels:
            return text
        for sentence in re.split(r"(?<=[.!?])\s+", text):
            observed = {label for label, _start, _end in compound_labels(sentence)}
            if set(labels).issubset(observed):
                return sentence
        return text

    @classmethod
    def _relation_display_references(
        cls,
        block_text: str,
        event_text: str,
        evidence_spans: tuple[tuple[int, int], ...] = (),
    ) -> tuple[list[str], list[str], list[str], bool]:
        """Return one relation-local display, or fail closed on ambiguity.

        A MinerU block may contain several reactions and several displays.  A
        relation therefore cannot inherit references from the entire block.
        The only extension beyond its evidence sentence is the immediately
        following sentence when that sentence consists solely of one printed
        display reference (and optional entry reference/punctuation).
        """

        refs = display_references(event_text)
        displays = list(dict.fromkeys([*refs.figures, *refs.tables]))
        if len(displays) > 1:
            return [], [], [], True
        if len(displays) == 1:
            return list(refs.figures), list(refs.tables), list(refs.entries), False

        valid_spans = [
            (start, end)
            for start, end in evidence_spans
            if isinstance(start, int)
            and not isinstance(start, bool)
            and isinstance(end, int)
            and not isinstance(end, bool)
            and 0 <= start < end <= len(block_text)
        ]
        if valid_spans:
            tail = block_text[max(end for _start, end in valid_spans) :]
        else:
            location = block_text.find(event_text)
            if location < 0:
                return [], [], list(refs.entries), False
            tail = block_text[location + len(event_text) :]
        next_sentences = sentence_spans(tail)
        if not next_sentences:
            return [], [], list(refs.entries), False
        candidate = next_sentences[0][0].strip()
        adjacent = display_references(candidate)
        adjacent_displays = list(dict.fromkeys([*adjacent.figures, *adjacent.tables]))
        residue = cls._DISPLAY_REFERENCE_TOKEN.sub("", candidate)
        residue = cls._ENTRY_REFERENCE_TOKEN.sub("", residue)
        residue = re.sub(r"\b(?:and|or)\b|&", "", residue, flags=re.I)
        residue = re.sub(r"[\s,;:.()\[\]]+", "", residue)
        if len(adjacent_displays) == 1 and not residue:
            return list(adjacent.figures), list(adjacent.tables), list(adjacent.entries), False
        return [], [], list(refs.entries), len(adjacent_displays) > 1 and not residue

    @classmethod
    def _compound_mentions_for_block(cls, block: RetrievedTextBlock, evidence_id: str) -> list[dict[str, object]]:
        """Return literal, OCR-space-tolerant label mentions without creating identities.

        MinerU sometimes separates a compound number and suffix (``2 a``).
        This normalizes only that typography in a retained text mention; it does
        not infer a missing label, expand a scope series, or create a structure.
        Citation tokens such as ``[15g]`` are deliberately excluded.
        """

        rows: list[dict[str, object]] = []
        text = cls._rule_text(block)
        for normalized, start, end in compound_labels(text):
            match = re.fullmatch(r"(?P<prefix>\d{1,3})(?P<suffix>[a-z]{1,3})?", normalized, flags=re.I)
            if match is None:
                continue
            if start and text[start - 1] == "[":
                continue
            # A two-digit ``36 h`` or ``24 h`` is a time measurement, not a
            # compound label.  Single-letter labels such as ``1h`` remain
            # representable, while condition units cannot leak into series IDs.
            if match.group("suffix") == "h" and len(match.group("prefix")) > 1:
                continue
            rows.append(
                {
                    "compound_label": normalized,
                    "mention_text": text[start:end],
                    "source_block_id": block.block_id,
                    "page_number": block.page_number,
                    "char_span": [start, end],
                    "evidence_ref": evidence_id,
                    "confidence": 0.98,
                    "status": "RULE_CONFIRMED",
                }
            )
        return rows

    @staticmethod
    def _template_provenance(block: RetrievedTextBlock, evidence_id: str) -> dict[str, object]:
        return {
            "evidence_ref": evidence_id,
            "source_block_id": block.block_id,
            "page_number": block.page_number,
        }

    @staticmethod
    def _merge_condition_role_values(*value_sets: list[str]) -> list[str]:
        """Keep the observed spelling while collapsing a stereodescriptor alias.

        A lexicon may intentionally normalize ``(R)-Ligand-X`` to
        ``Ligand-X``.  Both tokens refer to the same *textual condition agent*
        in one context, so emitting both would fabricate a second ligand.  The
        source spelling with the explicit descriptor is retained.
        """
        chosen: dict[str, str] = {}
        for value in (item for values in value_sets for item in values if isinstance(item, str) and item):
            # Repair only a layout-induced line break directly after a hyphen.
            # This normalized text stays an observed-name representation;
            # raw evidence is retained separately and no structure is made.
            display = re.sub(r"(?<=-)\s+(?=[A-Za-z0-9])", "", value)
            key = re.sub(r"^\((?:R|S|rac|±)\)-\s*", "", display, flags=re.I).casefold()
            existing = chosen.get(key)
            if existing is None or len(display) > len(existing):
                chosen[key] = display
        return sorted(chosen.values())

    def _template_roles(self, text: str, mentions: dict[str, list[RoleMention]]) -> dict[str, list[str]]:
        """Resolve observed condition roles, including a lossless H₂ text repair.

        Some MinerU captions lose only the ``2`` subscript in ``H₂ (70 atm)``.
        The bounded pattern below restores that display normalisation only when
        hydrogen is explicitly a pressure-bearing condition.  It remains text
        evidence and never emits a structure or a releaseable field.
        """

        # Repair only MinerU presentation markup (sup/sub tags and a line break
        # immediately adjacent to a hyphen) before matching the controlled
        # lexicon.  Raw evidence remains unchanged in ``evidence_records``.
        role_text = re.sub(r"<\s*/?\s*(?:sub|sup)\s*>", "", text, flags=re.I)
        role_text = re.sub(r"(?<=-)\s+|\s+(?=-)", "", role_text)
        _, normalized_mentions = self.entity_extractor.extract(role_text)
        roles, _ = self.role_resolver.resolve(role_text, normalized_mentions)
        if self._H2_CONDITION.search(text):
            roles["gases"] = sorted({*roles["gases"], "H2"})
        return roles

    def _condition_field_confidences(
        self,
        *,
        values: dict[str, object],
        roles: dict[str, list[str]],
        evidence_id: str,
    ) -> dict[str, dict[str, object]]:
        fields: dict[str, dict[str, object]] = {}
        for field in ("metal", "catalysts", "ligand", "solvents", "additives", "gases"):
            fields[field] = self._field_confidence(evidence_refs=[evidence_id] if roles[field] else [])
        for field in ("temperature_c", "pressure_atm", "time_h", "equivalents", "mol_percent", "yield_percent", "ee_percent", "dr", "substrate_catalyst_ratio"):
            value = values[field]
            fields[f"conditions.{field}"] = self._field_confidence(evidence_refs=[evidence_id] if value is not None and value != [] else [])
        return fields

    def _build_condition_templates(
        self,
        *,
        blocks: list[RetrievedTextBlock],
        evidence_by_block: dict[str, str],
        compound_mentions: list[dict[str, object]],
        condition_values_by_block: dict[str, dict[str, object]],
        condition_evidence_graph: dict[str, Any],
    ) -> list[dict[str, object]]:
        """Create only uniquely Scheme/Figure-bound condition templates.

        A condition caption does not contain a reaction edge.  It is retained as
        its own formal text object so the scope fusion stage can consume it
        without turning a graphical series into a guessed ``1a -> 2a`` event.
        """

        by_block: dict[str, list[dict[str, object]]] = defaultdict(list)
        for mention in compound_mentions:
            block_id = mention.get("source_block_id")
            if isinstance(block_id, str):
                by_block[block_id].append(mention)
        templates: list[dict[str, object]] = []
        for block in blocks:
            text = self._rule_text(block)
            refs = display_references(text)
            # The frozen template schema requires exactly one Scheme/Figure.
            # Table-only and mixed-display captions remain source evidence but
            # cannot be promoted to this template type.
            if len(refs.figures) != 1 or refs.tables or not self._CONDITION_TEMPLATE_CUE.search(text):
                continue
            evidence_id = evidence_by_block[block.block_id]
            _, role_mentions = self.entity_extractor.extract(text)
            roles = self._template_roles(text, role_mentions)
            values = dict(condition_values_by_block[block.block_id])
            # A text block can contain several independently labelled table
            # footnotes.  A template cannot safely select one merely because
            # it shares the source block: an explicit upstream selector is
            # needed.  Keep the evidence graph complete, but do not promote
            # any role or derivation to the template in that situation.
            all_condition_summary = self.condition_evidence_resolver.context_summary(condition_evidence_graph, block.block_id)
            primary_context_ids = {
                str(item.get("context_id"))
                for item in condition_evidence_graph.get("contexts", [])
                if isinstance(item, dict)
                and item.get("source_block_id") == block.block_id
                and item.get("context_label") is None
                and isinstance(item.get("context_id"), str)
            }
            # An unlabelled caption body is itself the condition template;
            # a following labelled note can apply to only selected entries.
            # Prefer that one primary context, while labelled-only table
            # notes remain unselected until an explicit row selector exists.
            if len(primary_context_ids) == 1:
                condition_summary = self.condition_evidence_resolver.context_summary(
                    condition_evidence_graph,
                    block.block_id,
                    context_ids=primary_context_ids,
                )
            elif len(all_condition_summary["context_ids"]) == 1:
                condition_summary = all_condition_summary
            else:
                condition_summary = {
                    "roles": {"catalysts": [], "ligand": [], "solvents": [], "additives": [], "gases": []},
                    "derived": {},
                    "context_ids": [],
                }
            for field in ("catalysts", "ligand", "solvents", "additives", "gases"):
                roles[field] = self._merge_condition_role_values(roles[field], condition_summary["roles"].get(field, []))
            ratio = condition_summary["derived"].get("substrate_catalyst_ratio")
            if isinstance(ratio, dict) and isinstance(ratio.get("value"), (int, float)):
                values["substrate_catalyst_ratio"] = float(ratio["value"])
            derived_condition_fields = [
                row for row in condition_evidence_graph.get("derived_fields", [])
                if isinstance(row, dict) and row.get("context_id") in condition_summary["context_ids"]
            ]
            has_content = any(value is not None and value != [] for value in values.values()) or any(roles.values())
            if not has_content:
                continue
            normalized_text = self.condition_evidence_resolver.normalize_text(text)
            metal_sources = [
                {
                    "raw_text": match.group(0),
                    "normalized_metal": metal,
                    "evidence_refs": [evidence_id],
                    "confidence": 0.98,
                }
                for match in self._METAL_SOURCE.finditer(text)
                for metal in roles["metal"]
                if re.search(rf"(?<![A-Za-z]){re.escape(metal)}(?![a-z])", normalized_text, re.I)
            ]
            figure_ref = refs.figures[0]
            template_id = f"condition-template-{sha256_value({'figure': figure_ref, 'block': block.block_id, 'text': text})[:16]}"
            templates.append(
                {
                    "condition_template_id": template_id,
                    "object_type": "CONDITION_TEMPLATE",
                    "source_blocks": [block.block_id],
                    "figure_refs": [figure_ref],
                    "table_refs": list(refs.tables),
                    "applicable_source_labels": sorted({str(item["compound_label"]) for item in by_block[block.block_id]}),
                    "metal": roles["metal"],
                    "metal_source_mentions": metal_sources,
                    "catalysts": roles["catalysts"],
                    "ligand": roles["ligand"],
                    "solvents": roles["solvents"],
                    "additives": roles["additives"],
                    "gases": roles["gases"],
                    "conditions": self._conditions_payload(values, evidence_id),
                    "condition_context_id": condition_summary["context_ids"][0] if len(condition_summary["context_ids"]) == 1 else None,
                    "derived_condition_fields": derived_condition_fields,
                    "field_confidences": self._condition_field_confidences(values=values, roles=roles, evidence_id=evidence_id),
                    "evidence_refs": [evidence_id],
                    "provenance": [self._template_provenance(block, evidence_id)],
                    "status": "CONDITION_TEMPLATE_CONFIRMED",
                }
            )
        return templates

    def _build_scope_relation_templates(
        self,
        *,
        blocks: list[RetrievedTextBlock],
        evidence_by_block: dict[str, str],
        compound_mentions: list[dict[str, object]],
        condition_templates: list[dict[str, object]],
    ) -> list[dict[str, object]]:
        """Build textual scope templates, never numbered reaction instances.

        This recognises an explicitly named substrate scope plus observed source
        and product *series*.  It intentionally leaves all member pairing to
        topology, label resolution, scope semantics, and series expansion.
        """

        mentions_by_block: dict[str, list[dict[str, object]]] = defaultdict(list)
        for mention in compound_mentions:
            block_id = mention.get("source_block_id")
            if isinstance(block_id, str):
                mentions_by_block[block_id].append(mention)
        by_figure: dict[str, list[RetrievedTextBlock]] = defaultdict(list)
        for block in blocks:
            refs = display_references(self._rule_text(block))
            if len(refs.figures) == 1 and not refs.tables:
                by_figure[refs.figures[0]].append(block)
        condition_ids_by_figure: dict[str, list[str]] = defaultdict(list)
        for template in condition_templates:
            template_id = template.get("condition_template_id")
            for figure_ref in template.get("figure_refs", []):
                if isinstance(template_id, str) and isinstance(figure_ref, str):
                    condition_ids_by_figure[figure_ref].append(template_id)

        templates: list[dict[str, object]] = []
        for figure_ref, figure_blocks in sorted(by_figure.items()):
            if not any(self._SCOPE_CUE.search(self._rule_text(block)) for block in figure_blocks):
                continue
            source_series = {
                match.group("series")
                for block in figure_blocks
                for match in self._SOURCE_SERIES.finditer(self._rule_text(block))
            }
            if len(source_series) != 1:
                continue
            source = next(iter(source_series))
            all_mentions = [mention for block in figure_blocks for mention in mentions_by_block[block.block_id]]
            product_series = {
                str(mention["compound_label"])[0 : len(str(mention["compound_label"])) - len(re.search(r"[a-z]+$", str(mention["compound_label"])).group(0))]
                for mention in all_mentions
                if re.search(r"[a-z]+$", str(mention.get("compound_label") or ""))
                and not str(mention["compound_label"]).startswith(source)
            }
            if len(product_series) != 1:
                continue
            product = next(iter(product_series))
            product_mentions = [mention for mention in all_mentions if str(mention.get("compound_label") or "").startswith(product)]
            if not product_mentions:
                continue
            evidence_blocks = [
                block
                for block in figure_blocks
                if self._SCOPE_CUE.search(self._rule_text(block))
                or self._SOURCE_SERIES.search(self._rule_text(block))
                or any(mention in mentions_by_block[block.block_id] for mention in product_mentions)
            ]
            evidence_refs = list(dict.fromkeys(evidence_by_block[block.block_id] for block in evidence_blocks))
            reaction_types = {
                mention.normalized_label
                for block in evidence_blocks
                for mention in self.entity_extractor.extract(self._rule_text(block))[1].get("reaction_types", [])
            }
            template_id = f"scope-relation-template-{sha256_value({'figure': figure_ref, 'source': source, 'product': product, 'evidence': evidence_refs})[:16]}"
            templates.append(
                {
                    "scope_relation_template_id": template_id,
                    "object_type": "SCOPE_RELATION_TEMPLATE",
                    "source_series": source,
                    "product_series": product,
                    "scope_type": "SUBSTRATE_SCOPE",
                    "reaction_type": next(iter(reaction_types)) if len(reaction_types) == 1 else None,
                    "applicable_conditions": sorted(set(condition_ids_by_figure.get(figure_ref, []))),
                    "product_label_mentions": product_mentions,
                    "figure_refs": [figure_ref],
                    "source_blocks": [block.block_id for block in evidence_blocks],
                    "evidence_refs": evidence_refs,
                    "provenance": [self._template_provenance(block, evidence_by_block[block.block_id]) for block in evidence_blocks],
                    "status": "SCOPE_RELATION_TEMPLATE_CONFIRMED",
                }
            )
        return templates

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
            labels, role_mentions = self.entity_extractor.extract(self._rule_text(block))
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
            resolved_roles, _ = self.role_resolver.resolve(self._rule_text(block), role_mentions)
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
                "text": self._rule_text(block),
                "raw_text": self._rule_text(block),
                "normalized_text": self.condition_evidence_resolver.normalize_text(self._rule_text(block)),
                "selection_reasons": list(block.selection_reasons),
                "text_window_char_span": list(block.text_window_char_span),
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
                "field_paths": [
                    "data.evidence_records",
                    "data.entities",
                    "data.compound_registry",
                    "data.compound_mentions",
                    "data.explicit_reaction_events",
                    "data.reaction_families",
                    "data.screening_reaction_variants",
                    "data.condition_templates",
                    "data.condition_evidence_graph",
                    "data.scope_relation_templates",
                    "data.symbol_definitions",
                ],
                "notes": "Text preserved from public document_layout.json; no private MinerU file was read.",
            }
            for block in blocks
        ]
        compound_mentions = [
            mention
            for block in blocks
            for mention in self._compound_mentions_for_block(block, evidence_by_block[block.block_id])
        ]
        condition_values_by_block = {
            block.block_id: self._condition_values(self._rule_text(block))
            for block in blocks
        }

        def classify_condition_roles(text: str) -> dict[str, list[str]]:
            _, role_mentions = self.entity_extractor.extract(text)
            return self._template_roles(text, role_mentions)

        condition_evidence_graph = self.condition_evidence_resolver.build(
            blocks=blocks,
            evidence_by_block=evidence_by_block,
            condition_values_by_block=condition_values_by_block,
            classify_roles=classify_condition_roles,
        )
        entities, registry = self._build_entities_and_registry(blocks=blocks, evidence_by_block=evidence_by_block)
        symbol_definitions = self.symbol_definition_extractor.extract(blocks, evidence_by_block)
        entity_id_by_label = {str(entity["normalized_label"]): str(entity["entity_id"]) for entity in entities if entity["entity_type"] == "COMPOUND_LABEL"}

        candidate_rows: list[dict[str, object]] = []
        candidate_issues: list[dict[str, object]] = []
        model_window_failures: list[dict[str, object]] = []
        candidate_backend: dict[str, object] = {"name": "OpenChemIE", "status": "NOT_CONFIGURED", "invoked_block_count": 0}
        configured_command = self.settings.openchemie_worker_command or self.settings.openchemie_command
        if configured_command:
            candidate_backend = {"name": "OpenChemIE", "status": "CONFIGURED", "command": list(configured_command), "worker_mode": bool(self.settings.openchemie_worker_command), "invoked_block_count": 0}
            try:
                for block in blocks:
                    result = self.candidate_provider.extract(block_id=block.block_id, text=block.text)
                    candidate_backend["invoked_block_count"] = int(candidate_backend["invoked_block_count"]) + 1
                    candidate_backend["status"] = result.status
                    if isinstance(result.backend.get("runtime"), dict):
                        candidate_backend["runtime"] = result.backend["runtime"]
                    candidate_rows.extend(result.candidates)
                    candidate_issues.extend(result.issues)
                    if result.status != "CANDIDATES_AVAILABLE":
                        runtime = result.backend.get("runtime") if isinstance(result.backend.get("runtime"), dict) else {}
                        issue_details = result.issues[0].get("details", {}) if result.issues and isinstance(result.issues[0], dict) else {}
                        failure_runtime = issue_details.get("runtime") if isinstance(issue_details, dict) and isinstance(issue_details.get("runtime"), dict) else runtime
                        failure_id = f"model-window-failure-{sha256_value({'block': block.block_id, 'text': block.text, 'status': result.status})[:16]}"
                        model_window_failures.append(
                            {
                                "failure_id": failure_id,
                                "status": "MODEL_WINDOW_FAILED",
                                "source_block_id": block.block_id,
                                "page_number": block.page_number,
                                "input_window": block.text,
                                "input_sha256": self._utf8_sha256(block.text),
                                "backend_status": result.status,
                                "exception_type": str(failure_runtime.get("error_type") or result.status),
                                "message": str(failure_runtime.get("message") or "OpenChemIE returned no candidate result for this text window."),
                                "traceback": str(failure_runtime.get("traceback") or ""),
                                "evidence_ref": evidence_by_block[block.block_id],
                            }
                        )
            finally:
                close = getattr(self.candidate_provider, "close", None)
                if callable(close):
                    close()

        candidate_backend["failed_window_count"] = len(model_window_failures)

        # Templates are first-class semantic objects.  They are built only from
        # literal text rules and evidence records; model candidates are neither
        # inputs nor a vote for any formal template field.
        condition_templates = self._build_condition_templates(
            blocks=blocks,
            evidence_by_block=evidence_by_block,
            compound_mentions=compound_mentions,
            condition_values_by_block=condition_values_by_block,
            condition_evidence_graph=condition_evidence_graph,
        )
        scope_relation_templates = self._build_scope_relation_templates(
            blocks=blocks,
            evidence_by_block=evidence_by_block,
            compound_mentions=compound_mentions,
            condition_templates=condition_templates,
        )

        captions = [block for block in blocks if block.block_type == "CAPTION"]
        caption_group_members = self._caption_group_members(layout)
        profiles: list[_ConditionProfile] = []
        for block in blocks:
            text = self._rule_text(block)
            if not self._STANDARD_PROFILE.search(text):
                continue
            _, role_mentions = self.entity_extractor.extract(text)
            roles, _ = self.role_resolver.resolve(text, role_mentions)
            values = condition_values_by_block[block.block_id]
            if any(value is not None and value != [] for value in values.values()) or any(roles.values()):
                profiles.append(_ConditionProfile(block.page_number, block.reading_order_index, evidence_by_block[block.block_id], block.block_id, values, roles))

        events: list[dict[str, object]] = []
        issues: list[dict[str, object]] = list(candidate_issues)
        latest_product: str | None = None
        latest_reactant: str | None = None
        latest_relation_page: int | None = None
        for block in blocks:
            text = self._rule_text(block)
            relations = self.relation_extractor.extract(text)
            if not relations:
                continue
            evidence_id = evidence_by_block[block.block_id]
            for relation in relations:
                event_text = self._relation_sentence(text, relation)
                _, role_mentions = self.entity_extractor.extract(event_text)
                direct_roles, unresolved_roles = self.role_resolver.resolve(event_text, role_mentions)
                direct_conditions = self._condition_values(event_text)
                use_standard = bool(self._USES_STANDARD.search(event_text))
                profile = self._nearest_profile(profiles, block) if use_standard else None
                merged_conditions, inherited_conditions, inherited_from = self._merge_standard_conditions(direct_conditions, profile, use_standard)
                merged_roles, inherited_roles = self._merge_standard_roles(direct_roles, profile, use_standard)
                # Bind only a relation-local unique display (or one immediately
                # adjacent pure display-reference sentence).  Never distribute
                # all references in a MinerU block across all of its events.
                figure_refs, table_refs, entry_refs, display_ambiguous = self._relation_display_references(
                    text,
                    event_text,
                    relation.evidence_spans,
                )
                if display_ambiguous:
                    issues.append({
                        "code": "DISPLAY_REFERENCE_AMBIGUOUS",
                        "message": f"Relation-local display reference is ambiguous in {block.block_id}.",
                        "severity": "WARNING",
                        "details": {"source_block_id": block.block_id, "event_text": event_text},
                    })
                reaction_types = sorted({mention.normalized_label for mention in role_mentions.get("reaction_types", [])})
                products = list(relation.product_labels)
                coreference_status = "NOT_APPLICABLE"
                status = "TEXT_CONFIRMED" if relation.reactant_labels and products else "TEXT_PARTIAL"
                event_evidence = [evidence_id]
                if not figure_refs and not table_refs and not display_ambiguous:
                    figure_refs, caption_evidence = self._caption_figure_evidence(
                        block=block,
                        reactant_labels=list(relation.reactant_labels),
                        captions=captions,
                        evidence_by_block=evidence_by_block,
                        caption_group_members=caption_group_members,
                    )
                    event_evidence.extend(caption_evidence)
                if relation.coreference_expected:
                    references = self.coreference.resolve(
                        text,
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
                for field in ("temperature_c", "pressure_atm", "time_h", "equivalents", "mol_percent", "yield_percent", "ee_percent", "dr", "substrate_catalyst_ratio"):
                    is_inherited = field in inherited_conditions
                    has_value = merged_conditions[field] is not None and merged_conditions[field] != []
                    field_confidences[f"conditions.{field}"] = self._field_confidence(evidence_refs=[inherited_from] if is_inherited and inherited_from else ([evidence_id] if has_value else []), inherited=is_inherited)
                event = {
                    "event_id": f"text-rxn-{len(events) + 1:03d}",
                    "object_type": "EXPLICIT_REACTION_EVENT",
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
                    "figure_refs": figure_refs,
                    "table_refs": table_refs,
                    "entry_refs": entry_refs,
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

        # The public reaction-events collection is the document-wide semantic
        # contract.  Complete an outcome event from an explicit substrate
        # context before any downstream visual stage sees it, so scene
        # selection is driven by article meaning rather than arrow direction.
        global_template_role_enriched = self._enrich_global_reaction_roles(
            events=events,
            blocks=blocks,
            evidence_by_block=evidence_by_block,
        )
        reaction_families, screening_reaction_variants = self._build_screening_reaction_semantics(
            events=events,
            blocks=blocks,
            evidence_by_block=evidence_by_block,
        )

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
        status_summary["EXPLICIT_REACTION_EVENT"] = len(events)
        status_summary["REACTION_FAMILY"] = len(reaction_families)
        status_summary["SCREENING_REACTION_VARIANT"] = len(screening_reaction_variants)
        status_summary["VARIANT_LABEL_UNRESOLVED"] = sum(
            1 for variant in screening_reaction_variants
            if variant["status"] == "VARIANT_LABEL_UNRESOLVED"
        )
        status_summary["CONDITION_TEMPLATE"] = len(condition_templates)
        status_summary["CONDITION_CONTEXT"] = len(condition_evidence_graph["contexts"])
        status_summary["CONDITION_LOADING_ROLE_UNRESOLVED"] = len(condition_evidence_graph["unresolved_bindings"])
        status_summary["SCOPE_RELATION_TEMPLATE"] = len(scope_relation_templates)
        status_summary["GLOBAL_TEMPLATE_ROLE_ENRICHED"] = global_template_role_enriched
        if model_window_failures:
            status_summary["MODEL_WINDOW_FAILED"] = len(model_window_failures)
        semantic_template_confirmed = bool(condition_templates or scope_relation_templates)
        if not events and semantic_template_confirmed:
            document_status = "SEMANTIC_TEMPLATES_CONFIRMED"
            module_status = ModuleStatus.SUCCESS
        elif not events:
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

        # Candidate-model failures remain explicit window failures.  They do
        # not invalidate independently rule-confirmed text templates, and they
        # can never be hidden as an empty model success or promote a field.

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
            "compound_mentions": compound_mentions,
            "reaction_events": events,
            "explicit_reaction_events": events,
            "reaction_families": reaction_families,
            "screening_reaction_variants": screening_reaction_variants,
            "condition_templates": condition_templates,
            "condition_evidence_graph": condition_evidence_graph,
            "scope_relation_templates": scope_relation_templates,
            "text_reactions": text_reactions,
            "symbol_definitions": symbol_definitions,
            "status_summary": dict(sorted(status_summary.items())),
            "document_status": document_status,
            "model_candidates": candidate_rows,
            "model_window_failures": model_window_failures,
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
                "explicit_reaction_event_count": len(events),
                "reaction_family_count": len(reaction_families),
                "screening_reaction_variant_count": len(screening_reaction_variants),
                "screening_variant_label_unresolved_count": sum(
                    1 for variant in screening_reaction_variants
                    if variant["status"] == "VARIANT_LABEL_UNRESOLVED"
                ),
                "condition_template_count": len(condition_templates),
                "condition_context_count": len(condition_evidence_graph["contexts"]),
                "condition_agent_count": len(condition_evidence_graph["agents"]),
                "condition_relation_count": len(condition_evidence_graph["relations"]),
                "derived_condition_field_count": len(condition_evidence_graph["derived_fields"]),
                "condition_unresolved_binding_count": len(condition_evidence_graph["unresolved_bindings"]),
                "scope_relation_template_count": len(scope_relation_templates),
                "global_template_role_enriched_count": global_template_role_enriched,
                "model_window_failure_count": len(model_window_failures),
                "candidate_count": len(candidate_rows),
                "symbol_definition_count": len(symbol_definitions),
            },
        )
