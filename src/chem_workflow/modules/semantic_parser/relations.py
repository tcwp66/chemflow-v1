"""Evidence-preserving, deterministic textual reaction relation rules."""

from __future__ import annotations

import re
from dataclasses import dataclass

from chem_workflow.modules.semantic_parser.normalizer import compound_labels


@dataclass(frozen=True)
class TextRelation:
    reactant_labels: tuple[str, ...]
    product_labels: tuple[str, ...]
    rule: str
    coreference_expected: bool = False


class ReactionRelationExtractor:
    """Extract only relations explicitly expressed by literal compound labels."""

    _LABEL = r"L\*|L\d{1,3}|\d{1,3}[a-z]{1,3}"
    _ARROW = re.compile(r"(?<![A-Za-z0-9])(?P<left>L\*|L\d{1,3}|\d{1,3}[a-z]{1,3})\s*(?:→|->|\u2192)\s*(?P<right>L\*|L\d{1,3}|\d{1,3}[a-z]{1,3})(?![A-Za-z0-9])")
    _OBTAINED_FROM = re.compile(r"(?<![A-Za-z0-9])(?P<product>L\*|L\d{1,3}|\d{1,3}[a-z]{1,3})\s+was\s+obtained\s+from\s+(?P<reactant>L\*|L\d{1,3}|\d{1,3}[a-z]{1,3})(?![A-Za-z0-9])", re.I)
    _CONVERTED_TO = re.compile(r"(?<![A-Za-z0-9])(?P<reactant>L\*|L\d{1,3}|\d{1,3}[a-z]{1,3})\s+(?:was\s+)?(?:converted|transformed)\s+(?:to|into)\s+(?P<product>L\*|L\d{1,3}|\d{1,3}[a-z]{1,3})(?![A-Za-z0-9])", re.I)
    _ACTION = re.compile(r"\b(?:afford(?:ed|ing)?|gave|yielded|provided)\b", re.I)
    _COREF_OBTAINED_FROM = re.compile(r"\b(?:the\s+)?(?:corresponding|above|resulting|desired|same)?\s*(?:product|intermediate)\s+was\s+obtained\s+from\s+(?P<reactant>L\*|L\d{1,3}|\d{1,3}[a-z]{1,3})(?![A-Za-z0-9])", re.I)

    def extract(self, text: str) -> list[TextRelation]:
        relations: list[TextRelation] = []
        for match in self._ARROW.finditer(text):
            relations.append(TextRelation((match.group("left"),), (match.group("right"),), "LABEL_ARROW"))
        for match in self._OBTAINED_FROM.finditer(text):
            relations.append(TextRelation((match.group("reactant"),), (match.group("product"),), "OBTAINED_FROM"))
        for match in self._CONVERTED_TO.finditer(text):
            relations.append(TextRelation((match.group("reactant"),), (match.group("product"),), "CONVERTED_TO"))
        # Keep action-verb matching inside one sentence and require that the
        # product label is close to the verb.  This avoids treating a noun such
        # as "yield" or an unrelated label in the next sentence as an edge.
        for sentence in re.split(r"(?<=[.!?])\s+", text):
            for match in self._ACTION.finditer(sentence):
                before = compound_labels(sentence[: match.start()])
                after = compound_labels(sentence[match.end() :])
                if before and after and after[0][1] <= 100:
                    relations.append(TextRelation((before[-1][0],), (after[0][0],), "ACTION_VERB"))
        for match in self._COREF_OBTAINED_FROM.finditer(text):
            relations.append(TextRelation((match.group("reactant"),), (), "COREFERENCE_PRODUCT", coreference_expected=True))
        unique: dict[tuple[tuple[str, ...], tuple[str, ...], bool], TextRelation] = {}
        for relation in relations:
            unique[(relation.reactant_labels, relation.product_labels, relation.coreference_expected)] = relation
        return list(unique.values())
