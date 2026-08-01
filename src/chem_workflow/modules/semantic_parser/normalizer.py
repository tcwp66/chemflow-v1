"""Deterministic extraction and normalization for textual units and references."""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class NormalizedMeasurement:
    label: str | None
    value: float
    unit: str
    raw_text: str
    start: int
    end: int


@dataclass(frozen=True)
class TextReferences:
    figures: tuple[str, ...]
    tables: tuple[str, ...]
    entries: tuple[str, ...]


_LIGAND_OR_ADJACENT_LABEL = re.compile(
    r"(?<![A-Za-z0-9])(?:\([RS]\)\s*-\s*)?"
    r"(?P<label>L\*|L\d{1,3}|\d{1,3}[a-z]{1,3})(?![A-Za-z0-9])",
    re.I,
)
_SPACED_SUFFIX_LABEL = re.compile(
    r"(?<![A-Za-z0-9])(?:\([RS]\)\s*-\s*)?"
    r"(?P<number>\d{1,3})[ \t]+(?P<suffix>[a-z])(?![A-Za-z0-9])",
    re.I,
)
_TEX_COMPOUND_LABEL = re.compile(
    r"(?<![A-Za-z0-9])(?P<prefix>\d{1,3})\s*\\(?:mathbf|mathrm|textbf)\s*\{\s*(?P<suffix>[a-z]{1,3})\s*\}(?![A-Za-z0-9])",
    re.I,
)
_TEX_SUPERSCRIPT_LABEL = re.compile(
    r"(?<![A-Za-z0-9])(?P<prefix>\d{1,3})\s*\^\s*\{\s*"
    r"\\(?:mathbf|mathrm|textbf)\s*\{\s*(?P<suffix>[a-z]{1,3})\s*\}\s*\}"
    r"(?![A-Za-z0-9])",
    re.I,
)
_TEX_NUMERIC_LABEL = re.compile(
    # Plain ``\mathrm{4}`` is pervasive inside molecular formulae (NaBH4,
    # OsO4, ...).  A source-only numeric ID is admitted here only when it is
    # explicitly bolded as a displayed compound label.
    r"(?<![A-Za-z0-9])\\(?:mathbf|textbf)\s*\{\s*(?P<label>\d{1,3})\s*\}(?![A-Za-z0-9])",
    re.I,
)
_STEREO_NUMERIC_LABEL = re.compile(
    r"(?<![A-Za-z0-9])\([RS]\)\s*-\s*(?P<label>\d{1,3})(?![A-Za-z0-9])",
    re.I,
)
_PARENTHESIZED_NUMERIC_LABEL = re.compile(
    r"(?<![A-Za-z0-9])\(\s*(?P<label>\d{1,3})\s*\)(?![A-Za-z0-9])",
    re.I,
)
_CHEMICAL_LABEL_CUE = (
    r"(?:compound|product|intermediate|substrate|reagent|fragment|core|moiety|"
    r"ketone|aldehyde|enal|enone|alcohol|diol|triol|nitrile|epoxynitrile|"
    r"epoxide|ester|ether|enol|lactol|mesylate|bromide|triterpene)"
)
_CUED_NUMERIC_LABEL = re.compile(
    rf"\b{_CHEMICAL_LABEL_CUE}\s+(?:\([RS]\)\s*-\s*)?(?P<label>\d{{1,3}})(?![A-Za-z0-9])",
    re.I,
)
_BARE_NUMERIC_LABEL = re.compile(r"(?<![A-Za-z0-9])(?P<label>\d{1,3})(?![A-Za-z0-9])")
PRODUCT_ACTION_PATTERN = (
    r"(?:afford(?:s|ed|ing)?|give(?:s|n|ing)|gave|provide(?:s|d|ing)|"
    r"deliver(?:s|ed|ing)|furnish(?:es|ed|ing)|produce(?:s|d|ing)|yield(?:ed|ing))"
)
_REACTION_ACTION = re.compile(
    # Bare ``yield`` is normally a result noun (``80% yield``), not a
    # transformation verb.  Treating it as a pivot can bind a compound on the
    # left to a wavelength or a printed Scheme identifier on the right.
    rf"\b(?:{PRODUCT_ACTION_PATTERN}|"
    r"(?:was|were|is|are)\s+obtained\s+from|"
    r"(?:(?:was|were|is|are)\s+)?(?:converted|transformed)\s+(?:to|into))\b",
    re.I,
)
_ARROW = re.compile(r"(?:->|\u2192|\u27f6)")
_HYPOTHETICAL_PREFIX = re.compile(
    r"\b(?:could|would|may|might|can|should)\s+"
    r"(?:(?:possibly|potentially|conceivably|likely|readily)\s+)?"
    r"(?:(?:have|be)\s+)?$",
    re.I,
)
_NONFACTUAL_PREFIX = re.compile(
    r"\b(?:"
    r"(?:could|would|may|might|can|should)\s+(?:possibly\s+)?(?:be\s+)?|"
    r"(?:did|does|do|was|were|is|are|has|have|had)\s+not\s+|"
    r"(?:was|were|is|are)\s+(?:expected|predicted|proposed|assumed|intended|planned)\s+to\s+(?:be\s+)?|"
    r"failed\s+to\s+|(?:was|were|is|are)\s+unable\s+to\s+(?:be\s+)?|"
    r"cannot\s+|rather\s+than\s+|not\s+|never\s+"
    r")(?:subsequently\s+)?$",
    re.I,
)
_NONFACTUAL_SENTENCE_CONTEXT = re.compile(
    r"\b(?:"
    r"in\s+(?:the|a|our)\s+(?:proposed|putative|hypothetical|plausible)?\s*mechanism|"
    r"mechanistically|mechanistic\s+(?:proposal|hypothesis|pathway)|"
    r"we\s+(?:propose|postulate|hypothesi[sz]e)\s+that|"
    r"(?:proposed|putative|hypothetical|plausible)\s+(?:pathway|intermediate)"
    r")\b",
    re.I,
)
_NEGATIVE_RESULT_BETWEEN = re.compile(r"\b(?:no|not|never)\b", re.I)
_NONFACTUAL_SENTENCE_START = re.compile(
    r"^\s*(?:if|assuming|supposing|provided\s+that|could|would|may|might|can|should)\b",
    re.I,
)
_NEGATED_SUBJECT_CONTEXT = re.compile(
    r"\b(?:no\s+(?:desired\s+)?(?:product|compound|intermediate)|neither\b.+\bnor)\b",
    re.I | re.S,
)

# A directly joined suffix is a conventional compound-series label, but a
# joined unit or common prose token is not.  This list is intentionally small
# and deterministic; ambiguous OCR is left unresolved instead of being
# promoted to a compound identity.
_NON_LABEL_SUFFIXES = {
    "and", "are", "as", "at", "atm", "bar", "but", "by", "cm", "did",
    "dr", "ee", "eq", "er", "for", "had", "has", "hr", "hrs", "hz", "in",
    "is", "kg", "mg", "min", "ml", "mm", "mol", "mpa", "nd", "nm", "not",
    "of", "on", "or", "per", "psi", "rd", "sec", "st", "the", "th", "to",
    "via", "was",
}
_SPACED_NON_LABEL_SUFFIXES = {"g", "h", "l", "m", "s"}
_NUMERIC_UNIT_OR_COUNT = re.compile(
    r"\s*(?:[%\u00b0]|(?:mg|g|kg|\u00b5g|ug|mmol|mol|\u00b5mol|umol|mL|\u00b5L|uL|"
    r"nm|\u00b5m|um|mm|cm|L|h|hr|hrs|min|mins|s|sec|seconds?|K|M|mM|\u00b5M|uM|atm|bar|MPa|psi|"
    r"equiv|eq\.?|examples?|cases?|steps?|days?|pages?|C)\b)",
    re.I,
)
_REFERENCE_PREFIX = re.compile(
    r"(?:Schemes?|Figures?|Figs?\.?|Tables?|entry|entries|page|pages|section|ref\.?|reference|year)\s*\(?\s*$",
    re.I,
)

_EXPLICIT_LABEL_PREFIX = re.compile(
    rf"\b{_CHEMICAL_LABEL_CUE}\s*(?:\(\s*)?$",
    re.I,
)
_SPECTROSCOPY_CONTEXT = re.compile(r"^\s*[,;/]*(?:\s*(?:and|or))?\s*(?:1?H|13C|19F|31P|NMR|DEPT|COSY|HSQC|HMBC)\b", re.I)
_RANGE_WITH_UNIT = re.compile(
    r"^\s*[-\u2013\u2014]\s*\d{1,3}(?:\.\d+)?\s*(?:%|\u00b0|h|hr|hrs|min|s|sec|C|K|atm|bar|MPa|psi|mg|g|kg|mmol|mol|mL|L|nm|cm|mm)\b",
    re.I,
)
_SENTENCE_ABBREVIATION = re.compile(
    r"(?:\b(?:equiv|eq|fig|ref|ca|vs|no)|\be\.g|\bi\.e)\.$",
    re.I,
)


def sentence_spans(text: str) -> list[tuple[str, int, int]]:
    """Split prose without treating chemistry abbreviations as full stops."""

    rows: list[tuple[str, int, int]] = []
    start = 0
    for match in re.finditer(r"[.!?]", text):
        end = match.end()
        if match.group(0) == "." and _SENTENCE_ABBREVIATION.search(text[start:end]):
            continue
        tail = text[end:]
        if tail and not re.match(r"(?:\s+|$|<sup\b|[\)\]\}\"'])", tail, re.I):
            continue
        sentence = text[start:end]
        if sentence.strip():
            rows.append((sentence, start, end))
        start = end
    if text[start:].strip():
        rows.append((text[start:], start, len(text)))
    return rows


def _inside_square_brackets(text: str, start: int, end: int) -> bool:
    """Return True for citation-like ``[12]``/``[15g]`` source spans."""

    left = text.rfind("[", 0, start + 1)
    right = text.find("]", end)
    return left >= 0 and right >= 0 and text.rfind("]", 0, start + 1) < left


def _inside_tex_math(text: str, start: int, end: int) -> bool:
    """Identify a bare number inside ``$...$`` math markup.

    Explicit bold-label patterns are collected separately.  This guard keeps
    formula subscripts such as the ``4`` in rendered NaBH4/OsO4 from becoming
    relational compound numbers merely because the sentence also has a verb.
    """

    left = text.rfind("$", 0, start + 1)
    right = text.find("$", end)
    return left >= 0 and right >= 0 and text.count("$", 0, start + 1) % 2 == 1


def _explicit_label_context(text: str, start: int, end: int) -> bool:
    left = text[max(0, start - 48) : start]
    if _EXPLICIT_LABEL_PREFIX.search(left):
        return True
    if start > 0 and text[start - 1] == "(":
        if end < len(text) and text[end] == ")":
            return True
        if re.match(r"\s*[-\u2013\u2014]\s*\d{1,3}[a-z]{1,3}\s*[,;)]", text[end:], re.I):
            return True
    return False


def _simple_tex_numeric_with_cue(text: str, start: int, end: int) -> bool:
    """Allow ``compound $3$`` while continuing to reject formula subscripts."""

    left = text.rfind("$", 0, start + 1)
    right = text.find("$", end)
    if left < 0 or right < 0 or text.count("$", 0, start + 1) % 2 != 1:
        return False
    if not re.fullmatch(r"\s*\d{1,3}\s*", text[left + 1 : right]):
        return False
    return bool(_EXPLICIT_LABEL_PREFIX.search(text[max(0, left - 48) : left]))


def _looks_like_locant(text: str, start: int, end: int) -> bool:
    if re.search(r"(?:^|\b)[A-Z]-\s*$", text[max(0, start - 8) : start]):
        return True
    tail = text[end : min(len(text), end + 64)]
    if re.match(r"\s*,", tail) and re.search(r",\s*\d+[a-z]?\s*[-\u2013\u2014]\s*[A-Za-z]", tail, re.I):
        return True
    prefix = text[max(0, start - 48) : start]
    return bool(re.match(r"\s*[-\u2013\u2014]\s*[A-Za-z]", tail, re.I) and re.search(r"\d[a-z]?\s*,", prefix, re.I))


def _numeric_source_candidate(text: str, start: int, end: int) -> bool:
    """Reject quantities, references, ratios and locants before ID creation."""

    if _inside_square_brackets(text, start, end):
        return False
    if _inside_tex_math(text, start, end) and not _simple_tex_numeric_with_cue(text, start, end):
        return False
    if _REFERENCE_PREFIX.search(text[max(0, start - 32) : start]):
        return False
    if _looks_like_locant(text, start, end):
        return False
    if _NUMERIC_UNIT_OR_COUNT.match(text[end:]):
        return False
    if start and text[start - 1] == "." and start > 1 and text[start - 2].isdigit():
        # A decimal component is never a standalone compound number.
        return False
    if end < len(text) and text[end] == "." and end + 1 < len(text) and text[end + 1].isdigit():
        return False
    left = text[max(0, start - 12) : start]
    right = text[end : min(len(text), end + 24)]
    if re.search(r"\d\s*[-\u2013\u2014]\s*$", left) or re.match(r"\s*[-\u2013\u2014]\s*\d", right):
        # A printed series/range is not one explicit compound identity and
        # must never be collapsed to either endpoint of a reaction edge.
        return False
    if re.search(r"\d\s*[:/]\s*$", left) or re.match(r"\s*[:/]\s*\d", right):
        return False
    if re.search(r"\d,$", left) or re.match(r",\d{3}\b", right):
        return False
    if _RANGE_WITH_UNIT.match(right):
        return False
    if re.match(r"\s*(?:[-\u2013]\s*[A-Za-z]|\(\s*\d{1,2}\s*H\s*\))", text[end:], re.I):
        # Name/ring locants such as ``2-methylene`` and ``3(2H)-furanone`` are
        # not printed compound identifiers.
        return False
    return True


def relation_context_is_nonfactual(
    sentence: str,
    pivot_start: int,
    pivot_end: int,
    product_start: int | None = None,
) -> bool:
    """Reject negated, expected, modal, or explicitly hypothetical relations.

    This is deliberately a source-factuality gate rather than a chemistry
    inference rule.  Ambiguous prose stays absent from the reaction universe
    until a stronger source-bound semantic path resolves it.
    """

    prefix = sentence[max(0, pivot_start - 160) : pivot_start]
    if _HYPOTHETICAL_PREFIX.search(prefix) or _NONFACTUAL_PREFIX.search(prefix):
        return True
    if _NONFACTUAL_SENTENCE_START.search(sentence):
        return True
    if _NEGATED_SUBJECT_CONTEXT.search(prefix):
        return True
    # A mechanistic qualifier is local to the clause before the pivot.  Do not
    # suppress an observed transformation merely because the sentence says
    # ``contrary to the proposed mechanism`` in a completed earlier clause.
    local_prefix = prefix.rsplit(",", 1)[-1]
    if _NONFACTUAL_SENTENCE_CONTEXT.search(local_prefix) or (
        _NONFACTUAL_SENTENCE_CONTEXT.search(prefix)
        and not re.search(r"\b(?:contrary|in\s+contrast)\s+to\b", prefix, re.I)
    ):
        return True
    if product_start is not None and product_start >= pivot_end:
        if _NEGATIVE_RESULT_BETWEEN.search(sentence[pivot_end:product_start]):
            return True
    return False


def _relation_numeric_spans(text: str) -> list[tuple[str, int, int]]:
    """Find bare numbers only when an explicit relation binds both sides.

    Pure numbers are common in pages, citations, quantities and atom locants.
    They therefore become compound-label candidates only in a sentence with a
    literal reaction action/arrow and at least one admissible number on each
    side.  This supplies ``3 and 7 produced 26`` without globally treating
    every integer as a chemical identity.
    """

    rows: list[tuple[str, int, int]] = []
    for sentence, sentence_start, _sentence_end in sentence_spans(text):
        pivots = [
            *(match for match in _REACTION_ACTION.finditer(sentence)),
            *(match for match in _ARROW.finditer(sentence)),
        ]
        for pivot in pivots:
            numbers = [
                (match.group("label"), sentence_start + match.start("label"), sentence_start + match.end("label"))
                for match in _BARE_NUMERIC_LABEL.finditer(sentence)
                if _numeric_source_candidate(
                    text,
                    sentence_start + match.start("label"),
                    sentence_start + match.end("label"),
                )
            ]
            pivot_start = sentence_start + pivot.start()
            pivot_end = sentence_start + pivot.end()
            before = [row for row in numbers if row[2] <= pivot_start]
            after = [row for row in numbers if row[1] >= pivot_end]
            if before and after and not relation_context_is_nonfactual(
                sentence,
                pivot.start(),
                pivot.end(),
                after[0][1] - sentence_start,
            ):
                rows.extend(before)
                rows.extend(after)
    return rows


def compound_labels(text: str) -> list[tuple[str, int, int]]:
    """Return normalised compound IDs while leaving source text as evidence.

    ``(R)-``/``(S)-`` belongs to the independent stereochemical evidence
    layer.  It is not a distinct compound identifier for text-to-figure role
    linkage.  PDF layout spacing such as ``2 a`` is similarly normalised only
    in the returned ID.
    """

    candidates: list[tuple[str, int, int, int]] = []

    for match in _LIGAND_OR_ADJACENT_LABEL.finditer(text):
        raw_label = re.sub(r"\s+", "", match.group("label"))
        label = raw_label.casefold()
        numeric_suffix = re.fullmatch(r"\d{1,3}(?P<suffix>[a-z]{1,3})", label, re.I)
        if numeric_suffix and numeric_suffix.group("suffix").casefold() in _NON_LABEL_SUFFIXES:
            continue
        if _inside_square_brackets(text, match.start(), match.end()):
            continue
        if _REFERENCE_PREFIX.search(text[max(0, match.start() - 32) : match.start()]):
            # ``Scheme 1a``/``Figure 2b``/``entry 4c`` name a display or
            # table row; the suffix does not turn them into compound labels.
            continue
        if numeric_suffix and _looks_like_locant(text, match.start(), match.end()):
            continue
        if numeric_suffix and _SPECTROSCOPY_CONTEXT.search(text[match.end() : match.end() + 72]):
            continue
        # ``3(2H)-furanone`` is a heterocycle descriptor, not compound 2h;
        # ordinary parenthesized series labels such as ``(2b)`` remain valid.
        if (
            numeric_suffix
            and numeric_suffix.group("suffix").casefold() == "h"
            and match.start() >= 2
            and text[match.start() - 1] == "("
            and text[match.start() - 2].isdigit()
            and match.end() < len(text)
            and text[match.end()] == ")"
        ):
            continue
        # Joined one-letter units are admitted only under an explicit compound
        # cue or parentheses; this keeps ``compound 4h`` representable while
        # rejecting OCR-compressed ``4h`` reaction times.
        if (
            numeric_suffix
            and numeric_suffix.group("suffix").casefold() in {"h", "k", "m", "s"}
            and not _explicit_label_context(text, match.start(), match.end())
        ):
            continue
        candidates.append((label, match.start(), match.end(), 30))

    for match in _SPACED_SUFFIX_LABEL.finditer(text):
        suffix = match.group("suffix").casefold()
        if (
            suffix in _SPACED_NON_LABEL_SUFFIXES
            or (match.group("suffix").isupper() and suffix in {"c", "d", "f", "k", "n", "p"})
            or _SPECTROSCOPY_CONTEXT.search(text[match.end() : match.end() + 72])
            or _looks_like_locant(text, match.start(), match.end())
            or _inside_square_brackets(text, match.start(), match.end())
            or _REFERENCE_PREFIX.search(text[max(0, match.start() - 32) : match.start()])
        ):
            continue
        candidates.append((f"{match.group('number')}{suffix}", match.start(), match.end(), 25))

    # MinerU can preserve a printed label such as ``2e`` as the literal TeX
    # fragment ``2 \mathbf { e }``.  This is typographic normalization only:
    # the source text, coordinates, and evidence remain untouched, and no
    # label absent from the document is created.
    for match in _TEX_COMPOUND_LABEL.finditer(text):
        if _REFERENCE_PREFIX.search(text[max(0, match.start() - 32) : match.start()]):
            continue
        candidates.append((f"{match.group('prefix')}{match.group('suffix')}".casefold(), match.start(), match.end(), 50))
    for match in _TEX_SUPERSCRIPT_LABEL.finditer(text):
        if _REFERENCE_PREFIX.search(text[max(0, match.start() - 32) : match.start()]):
            continue
        candidates.append((f"{match.group('prefix')}{match.group('suffix')}".casefold(), match.start(), match.end(), 55))
    for match in _TEX_NUMERIC_LABEL.finditer(text):
        if _REFERENCE_PREFIX.search(text[max(0, match.start() - 32) : match.start()]):
            continue
        candidates.append((match.group("label"), match.start(), match.end(), 50))
    for match in _STEREO_NUMERIC_LABEL.finditer(text):
        candidates.append((match.group("label"), match.start(), match.end(), 45))
    for match in _PARENTHESIZED_NUMERIC_LABEL.finditer(text):
        if _numeric_source_candidate(text, match.start("label"), match.end("label")):
            candidates.append((match.group("label"), match.start(), match.end(), 40))
    for match in _CUED_NUMERIC_LABEL.finditer(text):
        start, end = match.start("label"), match.end("label")
        if _numeric_source_candidate(text, start, end):
            candidates.append((match.group("label"), start, end, 35))
    candidates.extend((*row, 20) for row in _relation_numeric_spans(text))

    # Prefer the most source-specific representation when TeX, stereo or
    # parentheses overlap a bare relational number.  Distinct occurrences of
    # the same label remain distinct provenance-bearing mentions.
    selected: list[tuple[str, int, int, int]] = []
    for candidate in sorted(candidates, key=lambda item: (-item[3], item[1], -(item[2] - item[1]), item[0])):
        _label, start, end, _priority = candidate
        if any(start < other_end and other_start < end for _other, other_start, other_end, _other_priority in selected):
            continue
        selected.append(candidate)
    return [
        (label, start, end)
        for label, start, end, _priority in sorted(selected, key=lambda item: (item[1], item[2], item[0]))
    ]


class ConditionNormalizer:
    _TEMPERATURE = re.compile(r"(?<![A-Za-z0-9])(-?\d+(?:\.\d+)?)\s*(?:\u00b0\s*)?(C|K)\b", re.I)
    _PRESSURE = re.compile(r"(?<![A-Za-z0-9])(\d+(?:\.\d+)?)\s*(atm|bar|MPa|psi)\b", re.I)
    _TIME = re.compile(r"(?<![A-Za-z0-9])(\d+(?:\.\d+)?)\s*(h|hr|hrs|hour|hours|min|mins|minute|minutes)\b", re.I)
    _EQUIV = re.compile(r"(?<![A-Za-z0-9])(\d+(?:\.\d+)?)\s*(equiv|equivalents?)\b", re.I)
    _MOL_PERCENT = re.compile(r"(?<![A-Za-z0-9])(\d+(?:\.\d+)?)\s*mol\s*%", re.I)
    _YIELD = re.compile(r"(?<![A-Za-z0-9])(\d+(?:\.\d+)?)\s*%\s*(?:yield|isolated yield)\b", re.I)
    _EE = re.compile(r"(?<![A-Za-z0-9])(\d+(?:\.\d+)?)\s*%\s*ee\b", re.I)
    _DR = re.compile(r"(?<![A-Za-z0-9])(\d+(?::\d+)+)\s*(?:dr|d\.r\.)\b", re.I)

    @staticmethod
    def _measurement(match: re.Match[str], value: float, unit: str, label: str | None = None) -> NormalizedMeasurement:
        return NormalizedMeasurement(label, value, unit, match.group(0), match.start(), match.end())

    def extract(self, text: str) -> dict[str, object]:
        temperature = None
        if match := self._TEMPERATURE.search(text):
            raw_value, raw_unit = float(match.group(1)), match.group(2).upper()
            temperature = raw_value - 273.15 if raw_unit == "K" else raw_value
        pressure = None
        if match := self._PRESSURE.search(text):
            raw_value, raw_unit = float(match.group(1)), match.group(2).lower()
            factors = {"atm": 1.0, "bar": 1 / 1.01325, "mpa": 9.86923, "psi": 1 / 14.6959}
            pressure = raw_value * factors[raw_unit]
        time_h = None
        if match := self._TIME.search(text):
            raw_value, raw_unit = float(match.group(1)), match.group(2).lower()
            time_h = raw_value / 60.0 if raw_unit.startswith("min") else raw_value
        equivalents = [self._measurement(match, float(match.group(1)), "equiv") for match in self._EQUIV.finditer(text)]
        mol_percent = [self._measurement(match, float(match.group(1)), "mol%") for match in self._MOL_PERCENT.finditer(text)]
        yield_match, ee_match, dr_match = self._YIELD.search(text), self._EE.search(text), self._DR.search(text)
        return {
            "temperature_c": temperature,
            "pressure_atm": pressure,
            "time_h": time_h,
            "equivalents": equivalents,
            "mol_percent": mol_percent,
            "yield_percent": float(yield_match.group(1)) if yield_match else None,
            "ee_percent": float(ee_match.group(1)) if ee_match else None,
            "dr": dr_match.group(1) if dr_match else None,
        }


def display_references(text: str) -> TextReferences:
    figures = tuple(
        sorted(
            {
                f"{('Scheme' if match.group(1).casefold() == 'scheme' else 'Figure')} {match.group(2)}"
                for match in re.finditer(r"\b(Scheme|Figure|Fig\.?)\s*(\d+[A-Za-z]?)", text, re.I)
            }
        )
    )
    tables = tuple(sorted(set(f"Table {item}" for item in re.findall(r"\bTable\s*(\d+[A-Za-z]?)", text, re.I))))
    entries = tuple(sorted(set(f"entry {item}" for item in re.findall(r"\bentr(?:y|ies)\s*(\d+(?:[-–]\d+)?)", text, re.I))))
    return TextReferences(figures=figures, tables=tables, entries=entries)
