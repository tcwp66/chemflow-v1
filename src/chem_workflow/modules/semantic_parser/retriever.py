"""Retrieve potentially reaction-relevant public document-layout text blocks."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class RetrievedTextBlock:
    block_id: str
    page_number: int
    bbox: list[float]
    block_type: str
    source_type: str
    reading_order_index: int
    text: str
    selection_reasons: tuple[str, ...]


class ReactionTextRetriever:
    """Select public text/caption/table blocks without semantic model inference."""

    _PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
        ("COMPOUND_LABEL", re.compile(r"(?<![A-Za-z0-9])(?:L\*|L\d{1,3}|\d{1,3}[a-z]{1,3})(?![A-Za-z0-9])")),
        ("REACTION_ACTION", re.compile(r"\b(?:afford(?:ed)?|obtained from|yield(?:ed)?|gave|provided|converted|transformed|hydrogenat\w*|reduced|oxidized|coupl\w*)\b", re.I)),
        ("CONDITION", re.compile(r"(?:\b\d+(?:\.\d+)?\s*(?:\u00b0\s*C|K|atm|bar|MPa|psi|h|hr|min|mol\s*%|equiv)\b|under (?:the )?(?:standard|optimized) conditions)", re.I)),
        ("ROLE", re.compile(r"\b(?:catalyst|ligand|solvent|additive|base|gas|hydrogen|argon)\b", re.I)),
        ("DISPLAY_REFERENCE", re.compile(r"\b(?:Scheme|Figure|Fig\.?|Table|entry|entries)\s*\d+", re.I)),
        (
            "SYMBOL_DEFINITION",
            re.compile(
                r"(?ix)(?:\bwhere\s+)?(?:Ar|LG|R(?:[0-9¹²³]+)?|X|Y|L\d{1,3})\s*(?:=|:|represents|denotes|refers\s+to|is)\s*[^;\.\n]+|(?:asterisk|\*)\s*(?:denotes|indicates|marks|identifies|is)",
            ),
        ),
    )

    def retrieve(self, layout: dict[str, Any]) -> list[RetrievedTextBlock]:
        result: list[RetrievedTextBlock] = []
        for page in layout.get("pages", []):
            for collection_name in ("text_blocks", "captions", "table_blocks"):
                for block in page.get(collection_name, []):
                    text = block.get("content")
                    if not isinstance(text, str) or not text.strip():
                        continue
                    reasons = [name for name, pattern in self._PATTERNS if pattern.search(text)]
                    if collection_name in {"captions", "table_blocks"}:
                        reasons.append(collection_name.upper())
                    if not reasons:
                        continue
                    result.append(
                        RetrievedTextBlock(
                            block_id=block["block_id"],
                            page_number=int(block["page_number"]),
                            bbox=list(block["bbox"]),
                            block_type=block["block_type"],
                            source_type=block["source_type"],
                            reading_order_index=int(block.get("reading_order_index", 0)),
                            text=text.strip(),
                            selection_reasons=tuple(sorted(set(reasons))),
                        )
                    )
        return sorted(result, key=lambda item: (item.page_number, item.reading_order_index, item.block_id))
