"""Evidence-preserving, deterministic textual reaction relation rules."""

from __future__ import annotations

import re
from dataclasses import dataclass

from chem_workflow.modules.semantic_parser.normalizer import (
    PRODUCT_ACTION_PATTERN,
    compound_labels,
    relation_context_is_nonfactual,
    sentence_spans,
)


@dataclass(frozen=True)
class TextRelation:
    reactant_labels: tuple[str, ...]
    product_labels: tuple[str, ...]
    rule: str
    coreference_expected: bool = False
    evidence_text: str | None = None
    evidence_spans: tuple[tuple[int, int], ...] = ()


class ReactionRelationExtractor:
    """Extract only relations explicitly expressed by literal compound labels."""

    _ARROW = re.compile(r"(?:->|\u2192|\u27f6)")
    _OBTAINED_FROM = re.compile(r"\b(?:was|were|is|are)\s+obtained\s+from\b", re.I)
    _CONVERTED_TO = re.compile(
        r"\b(?:(?:was|were|is|are)\s+)?(?:subsequently\s+)?(?:converted|transformed)\s+(?:to|into)\b",
        re.I,
    )
    # ``yield`` without a verbal suffix is deliberately absent from the shared
    # action grammar; ``80% yield`` is a result noun, not a relation pivot.
    _ACTION = re.compile(rf"\b{PRODUCT_ACTION_PATTERN}\b", re.I)
    _COREF_OBTAINED_FROM = re.compile(
        r"\b(?:the\s+)?(?:corresponding|above|resulting|desired|same)?\s*"
        r"(?:product|intermediate)\s+(?:was|were|is|are)\s+obtained\s+from\b",
        re.I,
    )
    _CLAUSE_BOUNDARY = re.compile(r"[,;]|\b(?:which|that|whereas|while)\b", re.I)
    _GROUP_CONNECTOR = re.compile(
        r"\s*(?:,\s*)?(?:\+|\b(?:and|with|plus)\b)\s*"
        r"(?:(?:the\s+)?(?:compound|substrate|reagent|fragment|core|moiety|ketone|"
        r"aldehyde|enal|enone|alcohol|diol|nitrile|epoxide|ester|ether|enol|lactol)s?\s*)?",
        re.I,
    )
    _NON_PARTICIPANT_CUE = re.compile(
        r"\b(?:ligand|catalyst|photocatalyst|base|solvent|additive|entry|scheme|figure|table)\s*(?:\([^)]*\)\s*)?$",
        re.I,
    )
    _REACTION_BETWEEN = re.compile(
        r"\b(?:coupling\s+reaction|cross[\s-]?coupling\s+reaction|reaction)\b"
        r"(?:(?![.!?]).){0,120}?\bbetween\b",
        re.I,
    )
    _OUTCOME_PASSIVE = re.compile(r"\b(?:was|were)\s+(?:successfully\s+)?(?:obtained|isolated)\b", re.I)
    _OUTCOME_ACTIVE = re.compile(r"\b(?:we\s+)?(?:successfully\s+)?obtained\b", re.I)
    _OUTCOME_CUE = re.compile(
        r"\b(?:desired|corresponding|target|product)\b",
        re.I,
    )
    _RETROSYNTHETIC_CONTEXT = re.compile(
        r"\b(?:envisioned|planned|proposed|retrosynthetic|retrosynthesis|could|would|may|might|should)\b",
        re.I,
    )

    @staticmethod
    def _canonical_label(value: str) -> str:
        """Compare a literal figure/text ID without erasing its evidence."""

        compact = re.sub(r"\s+", "", value)
        compact = re.sub(r"^\([RS]\)-", "", compact, flags=re.I)
        return compact.casefold()

    @classmethod
    def _labels(cls, sentence: str) -> list[tuple[str, int, int]]:
        return [
            (cls._canonical_label(label), start, end)
            for label, start, end in compound_labels(sentence)
        ]

    @classmethod
    def _is_nonparticipant_label(cls, sentence: str, row: tuple[str, int, int]) -> bool:
        label, start, _end = row
        prefix = sentence[max(0, start - 48) : start]
        if re.fullmatch(r"l(?:\d{1,3}|\*)", label, re.I) and re.search(r"\bligand\b", prefix, re.I):
            return True
        return bool(cls._NON_PARTICIPANT_CUE.search(prefix))

    @classmethod
    def _trailing_reactant_group(
        cls,
        sentence: str,
        labels: list[tuple[str, int, int]],
        pivot: int,
    ) -> tuple[str, ...]:
        """Return one reactant, or a source-explicit connected reactant list."""

        before = [row for row in labels if row[2] <= pivot and not cls._is_nonparticipant_label(sentence, row)]
        if not before:
            return ()
        group = [before[-1]]
        saw_word_connector = False
        for candidate in reversed(before[:-1]):
            between = sentence[candidate[2] : group[0][1]]
            if cls._GROUP_CONNECTOR.fullmatch(between):
                group.insert(0, candidate)
                saw_word_connector = True
                continue
            if saw_word_connector and re.fullmatch(r"\s*,\s*", between):
                group.insert(0, candidate)
                continue
            break
        return tuple(row[0] for row in group)

    @classmethod
    def _leading_label_group(
        cls,
        sentence: str,
        labels: list[tuple[str, int, int]],
        pivot: int,
        *,
        stop_at_clause_boundary: bool,
    ) -> tuple[str, ...]:
        end = len(sentence)
        if stop_at_clause_boundary and (boundary := cls._CLAUSE_BOUNDARY.search(sentence, pivot)):
            end = boundary.start()
        after = [
            row for row in labels
            if row[1] >= pivot and row[2] <= end and not cls._is_nonparticipant_label(sentence, row)
        ]
        if not after:
            return ()
        group = [after[0]]
        saw_word_connector = False
        for candidate in after[1:]:
            between = sentence[group[-1][2] : candidate[1]]
            if cls._GROUP_CONNECTOR.fullmatch(between):
                group.append(candidate)
                saw_word_connector = True
                continue
            if saw_word_connector and re.fullmatch(r"\s*,\s*", between):
                group.append(candidate)
                continue
            break
        return tuple(row[0] for row in group)

    @staticmethod
    def _append(
        relations: list[TextRelation],
        reactants: tuple[str, ...],
        products: tuple[str, ...],
        rule: str,
        evidence_text: str,
        evidence_spans: tuple[tuple[int, int], ...],
    ) -> None:
        if reactants and products:
            relations.append(
                TextRelation(
                    reactants,
                    products,
                    rule,
                    evidence_text=evidence_text.strip(),
                    evidence_spans=evidence_spans,
                )
            )

    @classmethod
    def _cross_sentence_relations(cls, text: str) -> list[TextRelation]:
        """Bind an explicit reaction pair to one bounded observed outcome.

        This deliberately recognises only the paper-04 style contract:
        ``reaction between A/B`` followed within two sentences by one labelled
        product that was actually obtained or isolated.  Planning and
        retrosynthetic prose is excluded, and no unlabelled intermediate is
        bridged.
        """

        sentences = [
            (sentence.strip(), start, end)
            for sentence, start, end in sentence_spans(text)
            if sentence.strip()
        ]
        relations: list[TextRelation] = []
        for index, (source, source_start, source_end) in enumerate(sentences):
            source_pivot = cls._REACTION_BETWEEN.search(source)
            if source_pivot is None or cls._RETROSYNTHETIC_CONTEXT.search(source):
                continue
            source_labels = [
                row for row in cls._labels(source)
                if row[1] >= source_pivot.end() and not cls._is_nonparticipant_label(source, row)
            ]
            if len(source_labels) < 2:
                continue
            outcomes: list[tuple[str, tuple[str, ...], tuple[int, int]]] = []
            for outcome, outcome_start, outcome_end in sentences[index + 1 : index + 3]:
                if cls._REACTION_BETWEEN.search(outcome):
                    break
                if cls._RETROSYNTHETIC_CONTEXT.search(outcome):
                    continue
                labels = cls._labels(outcome)
                passive = cls._OUTCOME_PASSIVE.search(outcome)
                active = cls._OUTCOME_ACTIVE.search(outcome)
                product: tuple[str, ...] = ()
                product_row: tuple[str, int, int] | None = None
                pivot: re.Match[str] | None = passive or active
                if passive is not None:
                    before = [row for row in labels if row[2] <= passive.start()]
                    product_row = before[-1] if before else None
                elif active is not None:
                    after = [row for row in labels if row[1] >= active.end()]
                    product_row = after[0] if after else None
                if product_row is not None:
                    cue_window = outcome[max(0, product_row[1] - 120) : product_row[1]]
                    if cls._OUTCOME_CUE.search(cue_window):
                        product = (product_row[0],)
                if pivot is None or not product or relation_context_is_nonfactual(outcome, pivot.start(), pivot.end()):
                    continue
                outcomes.append((outcome, product, (outcome_start, outcome_end)))
            if len(outcomes) != 1:
                continue
            outcome, product, outcome_span = outcomes[0]
            relations.append(
                TextRelation(
                    tuple(row[0] for row in source_labels),
                    product,
                    "CROSS_SENTENCE_REACTION_OUTCOME",
                    evidence_text=f"{source} {outcome}",
                    evidence_spans=((source_start, source_end), outcome_span),
                )
            )
        return relations

    @classmethod
    def _is_nonfactual(
        cls,
        sentence: str,
        match: re.Match[str],
        product_start: int | None = None,
    ) -> bool:
        return relation_context_is_nonfactual(
            sentence,
            match.start(),
            match.end(),
            product_start,
        )

    def extract(self, text: str) -> list[TextRelation]:
        relations: list[TextRelation] = []
        for sentence, sentence_start, sentence_end in sentence_spans(text):
            evidence_spans = ((sentence_start, sentence_end),)
            labels = self._labels(sentence)
            if not labels:
                continue

            for match in self._ARROW.finditer(sentence):
                products = self._leading_label_group(
                    sentence,
                    labels,
                    match.end(),
                    stop_at_clause_boundary=True,
                )
                product_start = next(
                    (row[1] for row in labels if products and row[0] == products[0] and row[1] >= match.end()),
                    None,
                )
                if self._is_nonfactual(sentence, match, product_start):
                    continue
                self._append(
                    relations,
                    self._trailing_reactant_group(sentence, labels, match.start()),
                    products[:1],
                    "LABEL_ARROW",
                    sentence,
                    evidence_spans,
                )

            for match in self._OBTAINED_FROM.finditer(sentence):
                if self._is_nonfactual(sentence, match):
                    continue
                before = [row for row in labels if row[2] <= match.start()]
                products = (before[-1][0],) if before else ()
                reactants = self._leading_label_group(
                    sentence,
                    labels,
                    match.end(),
                    stop_at_clause_boundary=True,
                )
                self._append(relations, reactants, products, "OBTAINED_FROM", sentence, evidence_spans)

            for match in self._CONVERTED_TO.finditer(sentence):
                reactants = self._trailing_reactant_group(sentence, labels, match.start())
                products = self._leading_label_group(
                    sentence,
                    labels,
                    match.end(),
                    stop_at_clause_boundary=True,
                )
                product_start = next(
                    (row[1] for row in labels if products and row[0] == products[0] and row[1] >= match.end()),
                    None,
                )
                if self._is_nonfactual(sentence, match, product_start):
                    continue
                # Conversion wording denotes one labelled product.  A second
                # label after it needs its own explicit relation rather than an
                # inferred coproduct role.
                self._append(relations, reactants[-1:], products[:1], "CONVERTED_TO", sentence, evidence_spans)

            for match in self._ACTION.finditer(sentence):
                products = self._leading_label_group(
                    sentence,
                    labels,
                    match.end(),
                    stop_at_clause_boundary=True,
                )
                if products:
                    first_product = next(row for row in labels if row[0] == products[0] and row[1] >= match.end())
                    if (
                        first_product[1] - match.end() <= 120
                        and not self._is_nonfactual(sentence, match, first_product[1])
                    ):
                        self._append(
                            relations,
                            self._trailing_reactant_group(sentence, labels, match.start()),
                            products[:1],
                            "ACTION_VERB",
                            sentence,
                            evidence_spans,
                        )

            for match in self._COREF_OBTAINED_FROM.finditer(sentence):
                reactants = self._leading_label_group(
                    sentence,
                    labels,
                    match.end(),
                    stop_at_clause_boundary=True,
                )
                if reactants:
                    relations.append(
                        TextRelation(
                            reactants,
                            (),
                            "COREFERENCE_PRODUCT",
                            coreference_expected=True,
                            evidence_text=sentence.strip(),
                            evidence_spans=evidence_spans,
                        )
                    )

        relations.extend(self._cross_sentence_relations(text))

        unique: dict[
            tuple[tuple[str, ...], tuple[str, ...], str, bool, str | None, tuple[tuple[int, int], ...]],
            TextRelation,
        ] = {}
        for relation in relations:
            unique[(
                relation.reactant_labels,
                relation.product_labels,
                relation.rule,
                relation.coreference_expected,
                relation.evidence_text,
                relation.evidence_spans,
            )] = relation
        return list(unique.values())
