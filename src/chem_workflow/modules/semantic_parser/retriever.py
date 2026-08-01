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
    text_window_char_span: tuple[int, int] = (0, 0)
    rule_text: str | None = None


class ReactionTextRetriever:
    """Select public text/caption/table blocks without semantic model inference."""

    _PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
        ("COMPOUND_LABEL", re.compile(r"(?<![A-Za-z0-9])(?:L\*|L\d{1,3}|\d{1,3}[a-z]{1,3})(?![A-Za-z0-9])")),
        (
            "REACTION_ACTION",
            re.compile(
                r"\b(?:afford(?:ed|ing)?|obtain(?:ed|ing)?(?:\s+from)?|yield(?:ed|ing)?|"
                r"gave|provided|deliver(?:ed|ing)?|produc(?:e[sd]?|ing)|convert(?:ed|ing)?|"
                r"transform(?:ed|ing)?|hydrogenat\w*|reduced|oxidized|coupl\w*)\b",
                re.I,
            ),
        ),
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

    max_model_window_characters = 1400

    @classmethod
    def _bounded_reaction_window(cls, text: str) -> tuple[str, tuple[int, int], bool]:
        """Keep only matching sentences and immediate context for model input.

        Rules still see the complete public block elsewhere in the semantic
        adapter.  This bound applies only to the optional candidate model and
        prevents a dense MinerU page block from repeatedly cold-starting or
        overloading OpenChemIE.
        """

        if len(text) <= cls.max_model_window_characters:
            return text, (0, len(text)), False
        sentences = list(re.finditer(r"[^.!?。]+[.!?。]?", text, re.S))
        matched = [index for index, sentence in enumerate(sentences) if any(pattern.search(sentence.group(0)) for _, pattern in cls._PATTERNS)]
        if not matched:
            return text[: cls.max_model_window_characters], (0, cls.max_model_window_characters), True
        selected: list[re.Match[str]] = []
        for index in matched:
            for neighbour in (index - 1, index, index + 1):
                if 0 <= neighbour < len(sentences) and sentences[neighbour] not in selected:
                    selected.append(sentences[neighbour])
        selected.sort(key=lambda item: item.start())
        window = " ".join(item.group(0).strip() for item in selected).strip()
        if len(window) > cls.max_model_window_characters:
            window = window[: cls.max_model_window_characters]
        return window, (selected[0].start(), selected[-1].end()), True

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
                    full_text = text.strip()
                    window, char_span, bounded = self._bounded_reaction_window(full_text)
                    result.append(
                        RetrievedTextBlock(
                            block_id=block["block_id"],
                            page_number=int(block["page_number"]),
                            bbox=list(block["bbox"]),
                            block_type=block["block_type"],
                            source_type=block["source_type"],
                            reading_order_index=int(block.get("reading_order_index", 0)),
                            text=window,
                            selection_reasons=tuple(sorted({*reasons, *(("BOUNDED_REACTION_WINDOW",) if bounded else ())})),
                            text_window_char_span=char_span,
                            # ``text`` remains the bounded model input.  Rules
                            # retain the selected public block separately so a
                            # late scope-label mention cannot disappear merely
                            # because it lies outside the OpenChemIE window.
                            rule_text=full_text,
                        )
                    )
        return sorted(result, key=lambda item: (item.page_number, item.reading_order_index, item.block_id))
