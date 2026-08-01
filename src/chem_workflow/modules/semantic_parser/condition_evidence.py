"""Conservative, layout-independent condition evidence graph construction.

This module turns literal condition-list syntax into an auditable graph of
contexts, named agents, quantities, and relations.  It deliberately does not
resolve a chemical name to a structure or use chemical plausibility to repair
text.  A quantity is considered role-bound only when a single textual role is
explicit for its immediately associated agent phrase.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from chem_workflow.io import sha256_value


RoleClassifier = Callable[[str], dict[str, list[str]]]


class ConditionEvidenceResolver:
    """Build a source-faithful graph from any retrieved condition-bearing block."""

    graph_version = "condition-evidence-graph-1.0.0"
    _CONTEXT_CUE = re.compile(r"\b(?:conditions?|general procedure|typical procedure|entry|entries)\b", re.I)
    _FOOTNOTE_CUE = re.compile(r"(?:\bfootnote\b|^\s*\[?[a-z]\]?\s*(?:conditions?|:))", re.I)
    _FOOTNOTE_MARKER = re.compile(r"\[(?P<label>[a-z])\](?=\s)", re.I)
    _CONDITION_NUMERIC_CUE = re.compile(r"\b\d+(?:\.\d+)?\s*(?:mol\s*%|equiv(?:alents?)?|mmol|mL|uL|atm|bar|MPa|psi|h|hr|min|°?\s*C|K)\b", re.I)
    _STANDARD_CUE = re.compile(r"\b(?:standard|optimized|general|typical)\s+conditions?\b", re.I)
    _BRACKETED_COMPLEX = re.compile(r"\[[^\]\n]{1,320}\]")
    _METAL_TOKEN = re.compile(
        r"(?<![A-Za-z])(?:Ac|Ag|Al|Au|B|Ba|Be|Bi|Ca|Cd|Ce|Co|Cr|Cs|Cu|Dy|Er|Eu|Fe|Ga|Gd|Hf|Hg|In|Ir|K|La|Li|Lu|Mg|Mn|Mo|Na|Nb|Nd|Ni|Os|Pa|Pb|Pd|Pt|Rh|Ru|Sc|Sm|Sn|Sr|Ta|Tb|Ti|Tl|Tm|U|V|W|Y|Yb|Zn|Zr)(?![a-z])"
    )
    _AMOUNT_ITEM = re.compile(
        r"(?P<agent>(?:\[[^\]\n]{1,320}\]|[^,;\n]){1,240}?)\s*"
        r"\(\s*(?P<value>\d+(?:\.\d+)?)\s*"
        r"(?P<unit>mol\s*%|equiv(?:alents?)?|mmol|mol|mL|uL|L|atm|bar|MPa|psi)\s*\)",
        re.I,
    )
    _ROLE_BY_FIELD = {
        "catalysts": "CATALYST",
        "ligand": "LIGAND",
        "solvents": "SOLVENT",
        "additives": "ADDITIVE",
        "gases": "REAGENT",
    }

    @classmethod
    def normalize_text(cls, value: str) -> str:
        """Normalize presentation markup while leaving source text untouched."""
        text = re.sub(r"<\s*/?\s*(?:sub|sup)\s*>", "", value, flags=re.I)
        text = re.sub(r"\\(?:left|right)\b", "", text)
        # Repeatedly unwrap one simple LaTex presentation command.  This does
        # not interpret chemistry; it only makes a literal token searchable.
        previous = None
        while previous != text:
            previous = text
            text = re.sub(r"\\(?:mathsf|mathrm|text)\s*\{\s*([^{}]*)\s*\}", r"\1", text)
        text = text.replace("$", "").replace("{", "").replace("}", "")
        return re.sub(r"\s+", " ", text).strip()

    @classmethod
    def _clean_agent_phrase(cls, raw_name: str) -> tuple[str, str]:
        source = raw_name.strip(" ,;:\t\n")
        if ":" in source:
            source = source.rsplit(":", 1)[-1].strip()
        # Strip only a complete footnote token such as ``[e]`` or ``e)``.
        # Do not treat the first atom of a bracketed metal complex as a marker.
        source = re.sub(r"^(?:\[[a-z]\]|[a-z]\))\s*", "", source, flags=re.I)
        normalized = cls.normalize_text(source)
        bracket = re.search(r"\[[^\]]+\]", normalized)
        if bracket:
            compact = re.sub(r"\s+", "", bracket.group(0))
            normalized = compact
        return source, normalized.strip(" ,;:")

    @staticmethod
    def _quantity_kind(unit: str) -> str:
        normalized = re.sub(r"\s+", "", unit).casefold()
        if normalized == "mol%":
            return "LOADING"
        if normalized.startswith("equiv"):
            return "STOICHIOMETRY"
        return "AMOUNT"

    @classmethod
    def _context_type(cls, *, text: str, block_type: str) -> str:
        if cls._FOOTNOTE_CUE.search(text):
            return "TABLE_FOOTNOTE"
        if block_type.casefold() in {"table", "table_block"} or re.search(r"\bTable\s*\d+\b", text, re.I):
            return "TABLE_CONDITION"
        if block_type.casefold() in {"caption", "figure_caption"}:
            return "FIGURE_CAPTION"
        if cls._STANDARD_CUE.search(text):
            return "STANDARD_CONDITION"
        return "INLINE_CONDITION"

    @classmethod
    def _context_segments(cls, raw_text: str, normalized_text: str) -> list[tuple[str, str, int, str | None]]:
        """Split a multi-footnote block before binding agents to quantities.

        Table parsers often place notes ``[a]`` through ``[e]`` into one text
        block.  Treating that entire block as one condition set can combine a
        catalyst from one note with a ligand from another.  The split is purely
        typographic and keeps every note as its own context; it does not decide
        which note applies to a table row.
        """
        normalized_matches = list(cls._FOOTNOTE_MARKER.finditer(normalized_text))
        if not normalized_matches:
            return [(raw_text, normalized_text, 0, None)]
        raw_matches = list(cls._FOOTNOTE_MARKER.finditer(raw_text))
        raw_compatible = len(raw_matches) == len(normalized_matches) and [item.group("label").casefold() for item in raw_matches] == [item.group("label").casefold() for item in normalized_matches]
        segments: list[tuple[str, str, int, str | None]] = []
        # A figure caption can contain its primary condition sentence first
        # and a narrow applicability note (for example ``[a] 36 h``) last.
        # Preserve that prefix as its own unlabelled context instead of
        # dropping it while splitting the note.  Conversely, a table-note
        # block that starts at ``[a]`` has no such primary context.
        first_start = normalized_matches[0].start()
        if normalized_text[:first_start].strip():
            raw_prefix_end = raw_matches[0].start() if raw_compatible else len(raw_text)
            segments.append((raw_text[:raw_prefix_end], normalized_text[:first_start], 0, None))
        for index, match in enumerate(normalized_matches):
            normalized_end = normalized_matches[index + 1].start() if index + 1 < len(normalized_matches) else len(normalized_text)
            if raw_compatible:
                raw_start = raw_matches[index].start()
                raw_end = raw_matches[index + 1].start() if index + 1 < len(raw_matches) else len(raw_text)
                source = raw_text[raw_start:raw_end]
            else:
                source = raw_text
            segments.append((source, normalized_text[match.start():normalized_end], match.start(), match.group("label").casefold()))
        return segments

    @classmethod
    def _role_candidates(cls, *, raw_name: str, normalized_name: str, classify_roles: RoleClassifier) -> list[str]:
        role_fields = classify_roles(raw_name)
        roles = {
            role
            for field, role in cls._ROLE_BY_FIELD.items()
            if role_fields.get(field)
        }
        if any(cls._METAL_TOKEN.search(match.group(0)) for match in cls._BRACKETED_COMPLEX.finditer(normalized_name)):
            roles.add("CATALYST")
        lowered = normalized_name.casefold()
        if re.search(r"\bligand\b", lowered):
            roles.add("LIGAND")
        if re.search(r"\b(?:catalyst|precatalyst)\b", lowered):
            roles.add("CATALYST")
        if re.search(r"\bsolvent\b", lowered):
            roles.add("SOLVENT")
        if re.search(r"\b(?:additive|base)\b", lowered):
            roles.add("ADDITIVE")
        return sorted(roles)

    @classmethod
    def _agent_status(cls, role_candidates: list[str]) -> str:
        return "ROLE_CONFIRMED" if len(role_candidates) == 1 else "ROLE_UNRESOLVED"

    @staticmethod
    def _agent_id(context_id: str, normalized_name: str) -> str:
        return f"condition-agent-{sha256_value({'context': context_id, 'name': normalized_name})[:20]}"

    def build(
        self,
        *,
        blocks: list[Any],
        evidence_by_block: dict[str, str],
        condition_values_by_block: dict[str, dict[str, object]],
        classify_roles: RoleClassifier,
    ) -> dict[str, Any]:
        contexts: list[dict[str, Any]] = []
        agents: list[dict[str, Any]] = []
        relations: list[dict[str, Any]] = []
        derived_fields: list[dict[str, Any]] = []
        unresolved_bindings: list[dict[str, Any]] = []

        segments = [
            (block, *segment)
            for block in blocks
            for segment in self._context_segments(
                str(getattr(block, "rule_text", None) or getattr(block, "text", "")),
                self.normalize_text(str(getattr(block, "rule_text", None) or getattr(block, "text", ""))),
            )
        ]
        for block, raw_text, normalized_text, segment_start, context_label in segments:
            role_fields = classify_roles(normalized_text)
            has_values = bool(self._CONDITION_NUMERIC_CUE.search(normalized_text))
            if not has_values and not any(role_fields.values()) and not self._CONTEXT_CUE.search(normalized_text):
                continue
            evidence_id = evidence_by_block[str(block.block_id)]
            context_id = f"condition-context-{sha256_value({'block': block.block_id, 'start': segment_start, 'text': normalized_text})[:20]}"
            context = {
                "context_id": context_id,
                "source_block_id": str(block.block_id),
                "page_number": int(block.page_number),
                "context_type": self._context_type(text=normalized_text, block_type=str(block.block_type)),
                "context_label": context_label,
                "raw_text": raw_text,
                "normalized_text": normalized_text,
                "evidence_refs": [evidence_id],
                "status": "CONTEXT_CONFIRMED",
            }
            contexts.append(context)
            agents_by_name: dict[str, dict[str, Any]] = {}

            def ensure_agent(raw_name: str, *, start: int | None = None, end: int | None = None) -> dict[str, Any] | None:
                source_name, normalized_name = self._clean_agent_phrase(raw_name)
                if not normalized_name:
                    return None
                existing = agents_by_name.get(normalized_name.casefold())
                if existing is not None:
                    return existing
                role_candidates = self._role_candidates(
                    raw_name=source_name,
                    normalized_name=normalized_name,
                    classify_roles=classify_roles,
                )
                agent = {
                    "agent_id": self._agent_id(context_id, normalized_name),
                    "context_id": context_id,
                    "raw_name": source_name,
                    "normalized_name": normalized_name,
                    "role_candidates": role_candidates,
                    "role_status": self._agent_status(role_candidates),
                    "source_char_span": [segment_start + start, segment_start + end] if start is not None and end is not None else None,
                    "evidence_refs": [evidence_id],
                }
                agents_by_name[normalized_name.casefold()] = agent
                agents.append(agent)
                return agent

            for match in self._AMOUNT_ITEM.finditer(normalized_text):
                agent = ensure_agent(match.group("agent"), start=match.start("agent"), end=match.end("agent"))
                if agent is None:
                    continue
                unit = re.sub(r"\s+", "", match.group("unit"))
                quantity = {
                    "value": float(match.group("value")),
                    "unit": unit,
                    "raw_text": match.group(0),
                    "quantity_kind": self._quantity_kind(unit),
                    "evidence_refs": [evidence_id],
                }
                role_candidates = agent["role_candidates"]
                relation_status = "AGENT_QUANTITY_CONFIRMED" if agent["role_status"] == "ROLE_CONFIRMED" else "LOADING_ROLE_UNRESOLVED"
                relation = {
                    "relation_id": f"condition-relation-{sha256_value({'agent': agent['agent_id'], 'quantity': quantity})[:20]}",
                    "context_id": context_id,
                    "agent_id": agent["agent_id"],
                    "relation_type": "AGENT_HAS_LOADING" if quantity["quantity_kind"] == "LOADING" else "AGENT_HAS_QUANTITY",
                    "quantity": quantity,
                    "role_candidates": role_candidates,
                    "status": relation_status,
                    "evidence_refs": [evidence_id],
                }
                relations.append(relation)
                if relation_status != "AGENT_QUANTITY_CONFIRMED":
                    unresolved_bindings.append({
                        "context_id": context_id,
                        "agent_id": agent["agent_id"],
                        "relation_id": relation["relation_id"],
                        "status": "LOADING_ROLE_UNRESOLVED",
                        "evidence_refs": [evidence_id],
                    })

            # Retain lexical role observations that have no parenthesized
            # amount.  They are first-class text evidence but cannot drive a
            # stoichiometric derivation by themselves.
            for field, role in self._ROLE_BY_FIELD.items():
                for name in role_fields.get(field, []):
                    agent = ensure_agent(str(name))
                    if agent is not None and not agent["role_candidates"]:
                        agent["role_candidates"] = [role]
                        agent["role_status"] = "ROLE_CONFIRMED"

            catalyst_loadings = [
                relation
                for relation in relations
                if relation["context_id"] == context_id
                and relation["status"] == "AGENT_QUANTITY_CONFIRMED"
                and relation["relation_type"] == "AGENT_HAS_LOADING"
                and relation["role_candidates"] == ["CATALYST"]
                and relation["quantity"]["unit"].casefold() == "mol%"
            ]
            if len(catalyst_loadings) == 1:
                loading = catalyst_loadings[0]
                amount = float(loading["quantity"]["value"])
                if amount > 0:
                    derived_fields.append({
                        "derived_field_id": f"derived-condition-{sha256_value({'context': context_id, 'field': 'substrate_catalyst_ratio', 'relation': loading['relation_id']})[:20]}",
                        "context_id": context_id,
                        "field": "substrate_catalyst_ratio",
                        "value": 100.0 / amount,
                        "unit": "ratio",
                        "derivation_status": "DERIVED_FROM_EXPLICIT_STOICHIOMETRY",
                        "rule_id": "SUBSTRATE_CATALYST_RATIO_FROM_UNIQUE_CATALYST_MOL_PERCENT",
                        "formula": "100 / catalyst_loading_mol_percent",
                        "depends_on_relation_ids": [loading["relation_id"]],
                        "evidence_refs": [evidence_id],
                    })
            elif len(catalyst_loadings) > 1:
                unresolved_bindings.append({
                    "context_id": context_id,
                    "agent_id": None,
                    "relation_id": None,
                    "status": "CATALYST_LOADING_AMBIGUOUS",
                    "evidence_refs": [evidence_id],
                })

        return {
            "graph_version": self.graph_version,
            "contexts": contexts,
            "agents": agents,
            "relations": relations,
            "derived_fields": derived_fields,
            "unresolved_bindings": unresolved_bindings,
        }

    @staticmethod
    def context_summary(
        graph: dict[str, Any],
        source_block_id: str,
        *,
        context_ids: set[str] | None = None,
    ) -> dict[str, Any]:
        """Return only unique, confirmed facts for a source block.

        This is intentionally lossy in the safe direction: conflicting roles
        or multiple derivations remain absent from the returned values and
        stay represented in ``unresolved_bindings`` for review.
        """
        selected_context_ids = {
            str(item.get("context_id"))
            for item in graph.get("contexts", [])
            if isinstance(item, dict) and item.get("source_block_id") == source_block_id
        }
        if context_ids is not None:
            selected_context_ids &= {str(value) for value in context_ids}
        role_values: dict[str, list[str]] = {
            "catalysts": [], "ligand": [], "solvents": [], "additives": [], "gases": [],
        }
        role_to_field = {
            "CATALYST": "catalysts", "LIGAND": "ligand", "SOLVENT": "solvents",
            "ADDITIVE": "additives", "REAGENT": "gases",
        }
        for agent in graph.get("agents", []):
            if not isinstance(agent, dict) or agent.get("context_id") not in selected_context_ids or agent.get("role_status") != "ROLE_CONFIRMED":
                continue
            roles = agent.get("role_candidates")
            name = agent.get("normalized_name")
            if not isinstance(roles, list) or len(roles) != 1 or not isinstance(name, str):
                continue
            field = role_to_field.get(roles[0])
            if field is not None:
                role_values[field].append(name)
        derived: dict[str, dict[str, Any]] = {}
        for row in graph.get("derived_fields", []):
            if not isinstance(row, dict) or row.get("context_id") not in selected_context_ids:
                continue
            field = row.get("field")
            if isinstance(field, str):
                derived.setdefault(field, row)
        return {
            "roles": {field: sorted(set(values)) for field, values in role_values.items()},
            "derived": derived,
            "context_ids": sorted(selected_context_ids),
        }
