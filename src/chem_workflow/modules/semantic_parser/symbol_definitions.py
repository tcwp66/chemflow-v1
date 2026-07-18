"""Conservative symbol-definition extraction and structure-side binding.

Text definitions (for example ``where Ar = Ph``) are extracted separately from
crop observations.  Asterisks are deliberately not treated as molecular atoms
unless a supplied geometry observation proves a bond-endpoint attachment and
the paper explicitly describes an open connection.  The resolver records
evidence; it does not rewrite OCSR SMILES.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from chem_workflow.interfaces.base_module import BaseModule, ModuleExecution
from chem_workflow.io import atomic_write_json, load_json, sha256_file, sha256_value
from chem_workflow.modules.semantic_parser.retriever import RetrievedTextBlock
from chem_workflow.schemas.symbol_definitions import SCHEMA_NAME, SYMBOL_DEFINITIONS_SCHEMA
from chem_workflow.statuses.common import ModuleStatus


RESOLVER_VERSION = "symbol-definition-resolver-1.0.0"


@dataclass(frozen=True)
class SymbolDefinitionSettings:
    """Explicit inputs for the structure-side evidence layer."""

    chemical_semantics_path: Path
    structure_segments_path: Path
    ocsr_candidates_path: Path
    symbol_observations_path: Path | None = None


class SymbolDetector:
    """Collect literal symbols from OCR/observation sidecars and raw candidates.

    This intentionally does not infer geometry from a PNG.  A local visual/OCR
    adapter may provide a normalised observation with its detector coordinates;
    in its absence a model wildcard is reported as unknown rather than guessed.
    """

    _OCR_SYMBOL = re.compile(r"(?<![A-Za-z0-9])(?:Ar|HetAr|LG|R(?:[0-9¹²³′']+)?|X|Y|Z|\*|\[\*\]|[+−-]|[•·])(?![A-Za-z0-9])")

    def observations(self, raw: object) -> list[dict[str, Any]]:
        if raw is None:
            return []
        payload = raw.get("data", raw) if isinstance(raw, dict) else raw
        payload = payload.get("observations", payload) if isinstance(payload, dict) else payload
        if not isinstance(payload, list):
            raise ValueError("symbol observations must be an array or an object with an observations array.")
        result: list[dict[str, Any]] = []
        for index, value in enumerate(payload):
            if not isinstance(value, dict):
                raise ValueError(f"symbol observation {index} must be an object.")
            value = dict(value)
            if not isinstance(value.get("symbol"), str) and isinstance(value.get("symbol_text"), str):
                value["symbol"] = value["symbol_text"]
            if not isinstance(value.get("ocr_text"), str) and isinstance(value.get("symbol_text"), str):
                value["ocr_text"] = value["symbol_text"]
            value.setdefault("is_bond_connected", value.get("is_connected_to_bond", False))
            value.setdefault("is_bond_endpoint", value.get("is_at_bond_endpoint", False))
            value.setdefault("open_valence_evidence", value.get("has_open_valence_evidence", False))
            value.setdefault("annotation_region", bool(value.get("possible_annotation")) or bool(value.get("possible_footnote_marker")))
            value.setdefault("source_type", "SYMBOL_VISUAL_ADAPTER")
            if not isinstance(value.get("source_crop_path"), str) and isinstance(value.get("source_image_path"), str):
                value["source_crop_path"] = value["source_image_path"]
            if not isinstance(value.get("segment_id"), str) or not value["segment_id"]:
                raise ValueError(f"symbol observation {index} requires segment_id.")
            bbox = value.get("bbox")
            if bbox is not None and (not isinstance(bbox, list) or len(bbox) != 4 or not all(isinstance(item, (int, float)) for item in bbox)):
                raise ValueError(f"symbol observation {index} has invalid bbox.")
            if isinstance(value.get("symbol"), str) and value["symbol"].strip():
                result.append(dict(value))
                continue
            ocr_text = value.get("ocr_text")
            if not isinstance(ocr_text, str) or not ocr_text.strip():
                raise ValueError(f"symbol observation {index} requires symbol or ocr_text.")
            for match in self._OCR_SYMBOL.finditer(ocr_text):
                result.append({**value, "symbol": match.group(0), "ocr_text": match.group(0)})
        return result

    def wildcard_observations(self, targets: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for target in targets:
            segment_id = target.get("segment_id")
            if not isinstance(segment_id, str):
                continue
            for candidate in target.get("candidates", []):
                if not isinstance(candidate, dict) or candidate.get("status") != "SUCCESS":
                    continue
                raw = candidate.get("raw_smiles")
                if not isinstance(raw, str) or not re.search(r"(?:\[\*\]|\*)", raw):
                    continue
                rows.append(
                    {
                        "segment_id": segment_id,
                        "symbol": "*",
                        "bbox": None,
                        "source_type": "ocsr_candidate",
                        "source_crop_path": candidate.get("input_image_path"),
                        "candidate_id": candidate.get("candidate_id"),
                        "ocr_text": None,
                        "is_bond_connected": False,
                        "is_bond_endpoint": False,
                        "near_stereocenter": False,
                        "annotation_region": False,
                        "open_valence_evidence": False,
                        "semantic_open_connection": False,
                    }
                )
        return rows


class DefinitionExtractor:
    """Extract only literal, cited definitions from public text blocks."""

    _ASSIGNMENT = re.compile(
        r"(?ix)(?:\bwhere\s+)?(?P<symbol>Ar|HetAr|LG|R(?:[0-9¹²³′']+)?|X|Y|Z|L\d{1,3})\s*"
        r"(?P<verb>=|:|represents|denotes|refers\s+to|is)\s*(?P<value>[^;\.\n]{1,160})"
    )
    _ASTERISK = re.compile(r"(?ix)(?:\bthe\s+)?(?:asterisk|\*)\s*(?:denotes|indicates|marks|identifies|is)\s*(?P<value>[^;\.\n]{1,160})")
    _COMPOUND_RANGE = re.compile(r"(?ix)\bcompounds?\s+(?P<symbol>\d{1,3}[a-z]{1,3}\s*(?:-|–|to)\s*\d{1,3}[a-z]{1,3})\s+correspond\s+to\s+(?P<value>[^;\.\n]{1,160})")

    _CONTROLLED_FRAGMENTS = {
        "ph": ("phenyl", "c1ccccc1"),
        "phenyl": ("phenyl", "c1ccccc1"),
        "me": ("methyl", "[CH3]"),
        "methyl": ("methyl", "[CH3]"),
        "et": ("ethyl", "CC"),
        "ethyl": ("ethyl", "CC"),
    }

    @staticmethod
    def normalize_symbol(symbol: str) -> str:
        return symbol.strip().translate(
            str.maketrans(
                {
                    "\N{SUPERSCRIPT ONE}": "1",
                    "\N{SUPERSCRIPT TWO}": "2",
                    "\N{SUPERSCRIPT THREE}": "3",
                    "\N{PRIME}": "'",
                    "\N{RIGHT SINGLE QUOTATION MARK}": "'",
                    "\N{MINUS SIGN}": "-",
                }
            )
        )

    @staticmethod
    def _value(value: str) -> str:
        return re.sub(r"\s+", " ", value).strip(" ,:()")

    @classmethod
    def _controlled_value(cls, value: str) -> tuple[str | None, str | None, bool]:
        compact = value.strip().casefold()
        if compact in cls._CONTROLLED_FRAGMENTS:
            normalized, smiles = cls._CONTROLLED_FRAGMENTS[compact]
            return normalized, smiles, True
        return (value if value else None), None, False

    @staticmethod
    def _symbol_role(symbol: str) -> str:
        if symbol == "*":
            return "UNKNOWN_SYMBOL"
        if re.fullmatch(r"(?:Ar|HetAr|LG|R(?:\d+|')?|X|Y|Z)", symbol):
            return "R_GROUP_PLACEHOLDER"
        if re.fullmatch(r"L\d{1,3}", symbol):
            return "ENTITY_LABEL"
        if re.fullmatch(r"\d{1,3}[a-z]{1,3}\s*(?:-|–|to)\s*\d{1,3}[a-z]{1,3}", symbol):
            return "ENTITY_LABEL"
        return "UNKNOWN_SYMBOL"

    def extract(self, blocks: Iterable[RetrievedTextBlock], evidence_by_block: dict[str, str]) -> list[dict[str, Any]]:
        records: list[dict[str, Any]] = []
        for block in blocks:
            evidence_ref = evidence_by_block[block.block_id]
            matches: list[tuple[str, str, str, int, int]] = []
            for match in self._ASSIGNMENT.finditer(block.text):
                matches.append((match.group("symbol"), match.group("value"), "LITERAL_ASSIGNMENT", match.start(), match.end()))
            for match in self._ASTERISK.finditer(block.text):
                matches.append(("*", match.group("value"), "ASTERISK_LEGEND", match.start(), match.end()))
            for match in self._COMPOUND_RANGE.finditer(block.text):
                matches.append((match.group("symbol"), match.group("value"), "COMPOUND_RANGE", match.start(), match.end()))
            for ordinal, (symbol, raw_value, kind, start, end) in enumerate(matches, start=1):
                normalized = self.normalize_symbol(symbol)
                value = self._value(raw_value)
                resolved_value, resolved_smiles, exact = self._controlled_value(value)
                role = self._symbol_role(normalized)
                if normalized == "*" and re.search(r"stereo|stereogenic|chiral", value, re.I):
                    role = "STEREOCENTER_MARKER"
                status = "RESOLVED_FROM_TEXT"
                action = "CONTROLLED_EXPANSION_EVIDENCE_ONLY" if exact else "PRESERVE_AS_TEXT_DEFINITION"
                records.append(
                    {
                        "symbol_id": f"symbol-text-{sha256_value({'block': block.block_id, 'start': start, 'symbol': normalized})[:16]}",
                        "object_id": f"text:{block.block_id}:{ordinal}",
                        "segment_id": None,
                        "figure_object_id": None,
                        "symbol": symbol,
                        "normalized_symbol": normalized,
                        "bbox": None,
                        "role": role,
                        "is_molecular_atom": False,
                        "is_bond_connected": False,
                        "resolved_value": resolved_value,
                        "resolved_smiles": resolved_smiles,
                        "is_exact_structure_definition": exact,
                        "allow_dummy_atom_in_smiles": False,
                        "confidence": 0.98,
                        "status": status,
                        "recommended_action": action,
                        "ocsr_wildcard_detected": False,
                        "provenance": [
                            {
                                "source_type": self._source_type(block),
                                "page": block.page_number,
                                "bbox": None,
                                "text_bbox": block.bbox,
                                "evidence_text": block.text[start:end],
                                "evidence_ref": evidence_ref,
                                "reason": f"Explicit {kind.casefold()} in public text.",
                                "source_block_id": block.block_id,
                                "source_crop_path": None,
                            }
                        ],
                    }
                )
        return self._mark_definition_conflicts(records)

    @staticmethod
    def _source_type(block: RetrievedTextBlock) -> str:
        source_descriptor = f"{block.block_type} {block.source_type}".upper()
        if "CAPTION" in source_descriptor:
            return "figure_caption"
        if "TABLE" in source_descriptor:
            return "r_group_table"
        if "SCHEME" in source_descriptor:
            return "scheme_annotation"
        return "supporting_information" if "SI" in source_descriptor or "SUPPORT" in source_descriptor else "body_text"

    @staticmethod
    def _mark_definition_conflicts(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
        by_symbol: dict[str, set[str]] = {}
        for record in records:
            value = record.get("resolved_value")
            if isinstance(value, str) and value:
                by_symbol.setdefault(str(record["normalized_symbol"]), set()).add(value.casefold())
        conflicts = {symbol for symbol, values in by_symbol.items() if len(values) > 1}
        for record in records:
            if record["normalized_symbol"] in conflicts:
                record["status"] = "DEFINITION_CONFLICT"
                record["confidence"] = 0.0
                record["recommended_action"] = "AI_REVIEW_REQUIRED"
                record["resolved_smiles"] = None
                record["is_exact_structure_definition"] = False
                record["provenance"].append(
                    {
                        "source_type": "definition_comparison",
                        "page": None,
                        "bbox": None,
                        "text_bbox": None,
                        "evidence_text": None,
                        "evidence_ref": None,
                        "reason": "More than one explicit value was found for this symbol.",
                        "source_block_id": None,
                        "source_crop_path": None,
                    }
                )
        return records


class SymbolRoleClassifier:
    """Apply the strict non-guessing classification rules for one observation."""

    def classify(self, observation: dict[str, Any], definitions: list[dict[str, Any]]) -> dict[str, Any]:
        symbol = DefinitionExtractor.normalize_symbol(str(observation["symbol"]))
        candidate_definitions = [item for item in definitions if item["normalized_symbol"] == symbol]
        has_open_semantics = bool(observation.get("semantic_open_connection")) or any(
            item["role"] == "R_GROUP_PLACEHOLDER" and item["status"] == "RESOLVED_FROM_TEXT" for item in candidate_definitions
        )
        ocsr_wildcard = bool(observation.get("candidate_id")) or observation.get("ocsr_wildcard_detected") is True
        if symbol in {"+", "-", "−"}:
            return self._result("CHARGE_MARKER", False, False, False, 0.97, "RESOLVED", "PRESERVE_CHARGE_EVIDENCE", ocsr_wildcard)
        if symbol in {"•", "·"}:
            return self._result("RADICAL_MARKER", False, False, False, 0.97, "RESOLVED", "PRESERVE_RADICAL_EVIDENCE", ocsr_wildcard)
        if symbol in {"Ar", "HetAr", "R", "R1", "R2", "R3", "R'", "X", "Y", "Z", "LG"}:
            if candidate_definitions and all(item["status"] == "RESOLVED_FROM_TEXT" for item in candidate_definitions):
                return self._result("R_GROUP_PLACEHOLDER", False, False, False, 0.98, "RESOLVED_FROM_TEXT", "CONTROLLED_EXPANSION_EVIDENCE_ONLY", ocsr_wildcard)
            return self._result("R_GROUP_PLACEHOLDER", False, False, False, 0.0, "DEFINITION_NOT_FOUND", "REVIEW_REQUIRED", ocsr_wildcard)
        if symbol != "*":
            return self._result("UNKNOWN_SYMBOL", False, False, False, 0.0, "UNRESOLVED", "REVIEW_REQUIRED", ocsr_wildcard)
        if bool(observation.get("annotation_region")):
            return self._result("REACTION_ANNOTATION", False, False, False, 0.96, "RESOLVED", "REMOVE_ANNOTATION_FROM_OCSR_GRAPH", ocsr_wildcard)
        if bool(observation.get("near_stereocenter")) and not bool(observation.get("is_bond_endpoint")):
            return self._result("STEREOCENTER_MARKER", False, False, False, 0.94, "RESOLVED", "REMOVE_ANNOTATION_FROM_OCSR_GRAPH", ocsr_wildcard)
        if all(
            bool(observation.get(key))
            for key in ("is_bond_connected", "is_bond_endpoint", "open_valence_evidence")
        ) and has_open_semantics and not bool(observation.get("annotation_region")) and not bool(observation.get("near_stereocenter")):
            return self._result("DUMMY_ATOM", True, True, True, 0.92, "RESOLVED", "MARKUSH_ROUTE_NO_FINAL_RELEASE", ocsr_wildcard)
        return self._result("UNKNOWN_SYMBOL", False, bool(observation.get("is_bond_connected")), False, 0.0, "GEOMETRY_REQUIRED", "REVIEW_REQUIRED", ocsr_wildcard)

    @staticmethod
    def _result(role: str, is_atom: bool, connected: bool, allow_dummy: bool, confidence: float, status: str, action: str, wildcard: bool) -> dict[str, Any]:
        return {
            "role": role,
            "is_molecular_atom": is_atom,
            "is_bond_connected": connected,
            "allow_dummy_atom_in_smiles": allow_dummy,
            "confidence": confidence,
            "status": status,
            "recommended_action": action,
            "ocsr_wildcard_detected": wildcard,
        }


class SymbolStructureBinder:
    """Bind an observed symbol to exactly one textual definition, or keep it unresolved."""

    def bind(self, observation: dict[str, Any], definitions: list[dict[str, Any]], classification: dict[str, Any], segment: dict[str, Any]) -> dict[str, Any]:
        symbol = DefinitionExtractor.normalize_symbol(str(observation["symbol"]))
        matching = [item for item in definitions if item["normalized_symbol"] == symbol]
        related_blocks = {str(item) for item in observation.get("related_block_ids", []) if isinstance(item, str)}
        page = observation.get("page_number") if isinstance(observation.get("page_number"), int) else None

        def priority(item: dict[str, Any]) -> tuple[int, int, str]:
            provenance = item["provenance"][0]
            block = provenance.get("source_block_id")
            source = provenance["source_type"]
            local = 0 if block in related_blocks else 1
            source_rank = {"scheme_annotation": 0, "figure_caption": 1, "r_group_table": 2, "body_text": 3, "supporting_information": 4}.get(source, 9)
            page_distance = abs(int(provenance["page"]) - page) if page and isinstance(provenance.get("page"), int) else 0
            return local, source_rank * 10 + page_distance, str(item["symbol_id"])

        matching = sorted(matching, key=priority)
        chosen = matching[0] if matching else None
        result = dict(classification)
        result["resolved_value"] = chosen.get("resolved_value") if chosen else None
        result["resolved_smiles"] = chosen.get("resolved_smiles") if chosen else None
        result["is_exact_structure_definition"] = bool(chosen and chosen.get("is_exact_structure_definition"))
        if chosen and chosen["status"] == "DEFINITION_CONFLICT":
            result.update({"status": "DEFINITION_CONFLICT", "confidence": 0.0, "recommended_action": "AI_REVIEW_REQUIRED", "resolved_smiles": None, "is_exact_structure_definition": False})
        elif result["role"] == "R_GROUP_PLACEHOLDER" and chosen is None:
            result.update({"status": "DEFINITION_NOT_FOUND", "confidence": 0.0, "recommended_action": "REVIEW_REQUIRED"})
        if result["role"] == "STEREOCENTER_MARKER":
            result["resolved_value"] = None
            result["resolved_smiles"] = None
            result["is_exact_structure_definition"] = False
            result["allow_dummy_atom_in_smiles"] = False
        record = {
            "symbol_id": f"symbol-structure-{sha256_value({'segment': observation['segment_id'], 'symbol': symbol, 'bbox': observation.get('bbox'), 'candidate': observation.get('candidate_id')})[:16]}",
            "object_id": str(observation.get("object_id") or segment.get("figure_object_id") or observation["segment_id"]),
            "segment_id": str(observation["segment_id"]),
            "figure_object_id": segment.get("figure_object_id") if isinstance(segment.get("figure_object_id"), str) else None,
            "symbol": str(observation["symbol"]),
            "normalized_symbol": symbol,
            "bbox": observation.get("bbox"),
            **result,
            "provenance": self._provenance(observation, chosen, result),
        }
        return record

    @staticmethod
    def _provenance(observation: dict[str, Any], definition: dict[str, Any] | None, result: dict[str, Any]) -> list[dict[str, Any]]:
        rows = [
            {
                "source_type": str(observation.get("source_type") or "symbol_observation"),
                "page": observation.get("page_number") if isinstance(observation.get("page_number"), int) else None,
                "bbox": observation.get("bbox"),
                "text_bbox": None,
                "evidence_text": observation.get("ocr_text") if isinstance(observation.get("ocr_text"), str) else None,
                "evidence_ref": observation.get("evidence_ref") if isinstance(observation.get("evidence_ref"), str) else None,
                "reason": SymbolStructureBinder._reason(observation, result),
                "source_block_id": observation.get("source_block_id") if isinstance(observation.get("source_block_id"), str) else None,
                "source_crop_path": observation.get("source_crop_path") if isinstance(observation.get("source_crop_path"), str) else None,
            }
        ]
        if definition is not None:
            rows.extend(definition["provenance"])
        return rows

    @staticmethod
    def _reason(observation: dict[str, Any], result: dict[str, Any]) -> str:
        if result["role"] == "STEREOCENTER_MARKER":
            return "Symbol is near a stereogenic atom and is not located at a bond endpoint."
        if result["role"] == "DUMMY_ATOM":
            return "Observation proves a bond-endpoint open connection and the text supplies open-connection semantics."
        if result["status"] in {"DEFINITION_NOT_FOUND", "GEOMETRY_REQUIRED", "UNRESOLVED"}:
            return "Evidence is insufficient to treat the observed symbol as a molecular atom."
        return "Literal symbol observation retained without altering an OCSR candidate."


class ProvenanceRecorder:
    """Build module-level evidence records from resolved symbols."""

    @staticmethod
    def records(definitions: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
        values: list[dict[str, Any]] = []
        for item in definitions:
            first = item["provenance"][0]
            values.append(
                {
                    "evidence_id": f"symbol-evidence-{sha256_value(item['symbol_id'])[:16]}",
                    "producer": "symbol_definition_resolver",
                    "source_type": first["source_type"],
                    "source_ref": item["symbol_id"],
                    "source_hash": None,
                    "page": first["page"],
                    "bbox": first["bbox"],
                    "field_paths": ["data.definitions"],
                    "notes": first["reason"],
                }
            )
        return values


class SymbolDefinitionResolver(BaseModule):
    """Standalone structure-side resolver yielding a public semantic evidence file."""

    stage_id = "symbol_definition_resolver"
    schema_name = SCHEMA_NAME
    output_schema = SYMBOL_DEFINITIONS_SCHEMA

    def __init__(self, settings: SymbolDefinitionSettings) -> None:
        self.settings = settings
        self.detector = SymbolDetector()
        self.extractor = DefinitionExtractor()
        self.classifier = SymbolRoleClassifier()
        self.binder = SymbolStructureBinder()
        self.provenance_recorder = ProvenanceRecorder()

    def empty_data(self) -> dict[str, Any]:
        return {
            "document_id": "unavailable",
            "resolver_version": RESOLVER_VERSION,
            "source_chemical_semantics_path": "unavailable",
            "source_segments_path": "unavailable",
            "source_ocsr_candidates_path": "unavailable",
            "source_symbol_observations_path": None,
            "definitions": [],
            "status_summary": {"NO_SYMBOLS_DETECTED": 1},
            "document_status": "NO_SYMBOLS_DETECTED",
        }

    def execute(self, context, inputs: dict[str, dict[str, Any]]) -> ModuleExecution:
        del inputs
        paths = {
            "semantics": self.settings.chemical_semantics_path.resolve(),
            "segments": self.settings.structure_segments_path.resolve(),
            "ocsr": self.settings.ocsr_candidates_path.resolve(),
        }
        for name, path in paths.items():
            if not path.is_file():
                raise FileNotFoundError(f"{name} public JSON does not exist: {path}")
        semantic = _read_public_data(paths["semantics"])
        segments_data = _read_public_data(paths["segments"])
        ocsr = _read_public_data(paths["ocsr"])
        document_ids = {str(value.get("document_id")) for value in (semantic, segments_data, ocsr) if value.get("document_id") is not None}
        if len(document_ids) != 1:
            raise ValueError("symbol resolver inputs must share one document_id.")
        document_id = document_ids.pop()
        text_definitions = [item for item in semantic.get("symbol_definitions", []) if isinstance(item, dict)]
        segments = {str(item["segment_id"]): item for item in segments_data.get("segments", []) if isinstance(item, dict) and isinstance(item.get("segment_id"), str)}
        observations_raw = load_json(self.settings.symbol_observations_path.resolve()) if self.settings.symbol_observations_path is not None else None
        observations = self.detector.observations(observations_raw)
        wildcard_segments = {
            str(item["segment_id"])
            for item in self.detector.wildcard_observations(candidate for candidate in ocsr.get("targets", []) if isinstance(candidate, dict))
        }
        for observation in observations:
            if DefinitionExtractor.normalize_symbol(str(observation["symbol"])) == "*" and str(observation["segment_id"]) in wildcard_segments:
                observation["ocsr_wildcard_detected"] = True
        observed_symbols = {
            (str(item["segment_id"]), DefinitionExtractor.normalize_symbol(str(item["symbol"])))
            for item in observations
        }
        observations.extend(
            item
            for item in self.detector.wildcard_observations(candidate for candidate in ocsr.get("targets", []) if isinstance(candidate, dict))
            if (str(item["segment_id"]), "*") not in observed_symbols
        )
        resolved: list[dict[str, Any]] = []
        issues: list[dict[str, Any]] = []
        for observation in observations:
            segment = segments.get(str(observation["segment_id"]))
            if segment is None:
                issues.append({"code": "SYMBOL_SEGMENT_NOT_FOUND", "message": "Symbol observation does not reference a known structure segment.", "severity": "WARNING", "details": {"segment_id": observation["segment_id"]}})
                continue
            if not isinstance(observation.get("source_crop_path"), str):
                crop_path = segment.get("structure_crop_path") or segment.get("bbox_crop_path")
                if isinstance(crop_path, str):
                    observation["source_crop_path"] = crop_path
            classified = self.classifier.classify(observation, text_definitions)
            record = self.binder.bind(observation, text_definitions, classified, segment)
            resolved.append(record)
        summary = Counter(str(item["status"]) for item in resolved)
        needs_review = any(item["status"] in {"DEFINITION_NOT_FOUND", "DEFINITION_CONFLICT", "GEOMETRY_REQUIRED", "UNRESOLVED"} for item in resolved)
        if not resolved:
            document_status, module_status = "NO_SYMBOLS_DETECTED", ModuleStatus.NO_DATA
            summary[document_status] = 1
        elif needs_review:
            document_status, module_status = "REVIEW_REQUIRED", ModuleStatus.REVIEW_REQUIRED
        else:
            document_status, module_status = "SYMBOLS_RESOLVED", ModuleStatus.SUCCESS
        output_path = context.artifact_dir / self.stage_id / "symbol_definitions.json"
        data = {
            "document_id": document_id,
            "resolver_version": RESOLVER_VERSION,
            "source_chemical_semantics_path": str(paths["semantics"]),
            "source_segments_path": str(paths["segments"]),
            "source_ocsr_candidates_path": str(paths["ocsr"]),
            "source_symbol_observations_path": str(self.settings.symbol_observations_path.resolve()) if self.settings.symbol_observations_path else None,
            "definitions": resolved,
            "status_summary": dict(sorted(summary.items())),
            "document_status": document_status,
        }
        context.prepare()
        atomic_write_json(output_path, data)
        return ModuleExecution(
            status=module_status,
            data=data,
            provenance=self.provenance_recorder.records(resolved),
            issues=issues,
            metrics={"symbol_observation_count": len(observations), "resolved_symbol_count": len(resolved), "review_required_count": sum(item["status"] in {"DEFINITION_NOT_FOUND", "DEFINITION_CONFLICT", "GEOMETRY_REQUIRED", "UNRESOLVED"} for item in resolved)},
        )


def _read_public_data(path: Path) -> dict[str, Any]:
    value = load_json(path)
    if not isinstance(value, dict):
        raise ValueError(f"Input JSON must be an object: {path}")
    data = value.get("data", value)
    if not isinstance(data, dict):
        raise ValueError(f"Input JSON has no data object: {path}")
    return data
