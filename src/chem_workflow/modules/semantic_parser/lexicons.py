"""Controlled lexical role classification; no structure expansion occurs here."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import yaml


@dataclass(frozen=True)
class RoleMention:
    role: str
    normalized_label: str
    matched_text: str
    start: int
    end: int


def default_lexicon_path() -> Path:
    return Path(__file__).resolve().parents[4] / "config" / "chemical_lexicons.yaml"


class ControlledLexicon:
    def __init__(self, path: Path | None = None) -> None:
        chosen = (path or default_lexicon_path()).resolve()
        payload = yaml.safe_load(chosen.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError(f"Chemical lexicon must be a mapping: {chosen}")
        self.path = chosen
        self.roles: dict[str, dict[str, tuple[str, ...]]] = {}
        for role, entries in payload.items():
            if not isinstance(entries, dict):
                continue
            self.roles[str(role)] = {
                str(label): tuple(alias for alias in aliases if isinstance(alias, str) and alias.strip())
                for label, aliases in entries.items()
                if isinstance(aliases, list)
            }

    def find(self, text: str, role: str) -> list[RoleMention]:
        matches: list[RoleMention] = []
        for normalized, aliases in self.roles.get(role, {}).items():
            for alias in aliases:
                pattern = re.compile(rf"(?<![A-Za-z0-9]){re.escape(alias)}(?![A-Za-z0-9])", re.IGNORECASE)
                for match in pattern.finditer(text):
                    matches.append(RoleMention(role, normalized, match.group(0), match.start(), match.end()))
        unique: dict[tuple[str, int, int], RoleMention] = {}
        for item in matches:
            unique[(item.normalized_label, item.start, item.end)] = item
        return sorted(unique.values(), key=lambda item: (item.start, item.end, item.normalized_label))

    def classify_all(self, text: str) -> dict[str, list[RoleMention]]:
        return {role: self.find(text, role) for role in self.roles}
