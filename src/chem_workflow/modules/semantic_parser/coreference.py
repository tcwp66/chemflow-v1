"""Conservative text-only compound coreference handling."""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class CoreferenceMention:
    mention_text: str
    resolved_label: str | None
    status: str


class CompoundCoreferenceResolver:
    _REFERENCE = re.compile(
        r"\b(?:the\s+)?(?:corresponding|above|resulting|desired|same)?\s*(product|intermediate|olefin|substrate)\b",
        re.I,
    )

    def resolve(self, text: str, *, latest_product: str | None, latest_reactant: str | None) -> list[CoreferenceMention]:
        mentions: list[CoreferenceMention] = []
        for match in self._REFERENCE.finditer(text):
            kind = match.group(1).casefold()
            if kind in {"product", "intermediate"} and latest_product:
                mentions.append(CoreferenceMention(match.group(0), latest_product, "RESOLVED"))
            elif kind in {"olefin", "substrate"} and latest_reactant:
                mentions.append(CoreferenceMention(match.group(0), latest_reactant, "RESOLVED"))
            else:
                mentions.append(CoreferenceMention(match.group(0), None, "COREFERENCE_UNRESOLVED"))
        return mentions
