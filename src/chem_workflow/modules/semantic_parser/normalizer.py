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


_COMPOUND_LABEL = re.compile(r"(?<![A-Za-z0-9])(?:L\*|L\d{1,3}|\d{1,3}[a-z]{1,3})(?![A-Za-z0-9])")


def compound_labels(text: str) -> list[tuple[str, int, int]]:
    return [(match.group(0), match.start(), match.end()) for match in _COMPOUND_LABEL.finditer(text)]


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
