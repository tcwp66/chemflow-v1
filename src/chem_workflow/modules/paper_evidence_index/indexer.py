"""Build one deterministic, paper-local index from public V2 artifacts."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
import re
from typing import Any

from chem_workflow.interfaces.base_module import ModuleExecution
from chem_workflow.io import atomic_write_json, load_json, sha256_file, sha256_value, write_jsonl
from chem_workflow.modules.paper_evidence_index.contract import PaperEvidenceIndexModule
from chem_workflow.modules.semantic_parser.normalizer import display_references, sentence_spans
from chem_workflow.modules.semantic_parser.relations import ReactionRelationExtractor
from chem_workflow.statuses.common import ModuleStatus


INDEX_VERSION = "paper-evidence-index-1.2.0"
_SOURCE_SHA256 = re.compile(r"^[0-9a-fA-F]{64}$")
_DISPLAY_REFERENCE_TOKEN = re.compile(
    r"\b(?:Scheme|Figure|Fig\.?|Table)\s*\d+[A-Za-z]?\b",
    re.I,
)
_ENTRY_REFERENCE_TOKEN = re.compile(r"\bentr(?:y|ies)\s*\d+(?:[-\u2013\d]+)?\b", re.I)


@dataclass(frozen=True)
class PaperEvidenceIndexerSettings:
    document_layout_path: Path
    chemical_semantics_path: Path
    si_layout_paths: tuple[Path, ...] = ()


class PaperEvidenceIndexer(PaperEvidenceIndexModule):
    """Indexes existing layout/semantic evidence without parser or model calls."""

    public_artifact_filename = "paper_evidence_index.json"

    def __init__(self, settings: PaperEvidenceIndexerSettings) -> None:
        self.settings = settings

    def execute(self, context, inputs: dict[str, dict[str, Any]]) -> ModuleExecution:
        del inputs
        layout_path = self.settings.document_layout_path.resolve()
        semantics_path = self.settings.chemical_semantics_path.resolve()
        si_layout_paths = tuple(path.resolve() for path in self.settings.si_layout_paths)
        layout, semantics = _data(layout_path), _data(semantics_path)
        document_id = _same_document(layout, semantics)
        evidence_labels, evidence_reactions, evidence_kinds = _semantic_evidence_links(semantics)
        records = _semantic_records(document_id, semantics, evidence_labels, evidence_reactions, evidence_kinds)
        records.extend(_layout_records(document_id, layout, evidence_labels))
        known_labels = {
            str(row["compound_label"])
            for row in semantics.get("compound_registry", [])
            if isinstance(row, dict) and isinstance(row.get("compound_label"), str)
        }
        si_sources: list[dict[str, Any]] = []
        seen_si_source_hashes: set[str] = set()
        for index, si_layout_path in enumerate(si_layout_paths, start=1):
            si_layout = _data(si_layout_path)
            si_identity = _validated_si_identity(
                layout=si_layout,
                main_layout=layout,
                path=si_layout_path,
                seen_source_hashes=seen_si_source_hashes,
            )
            si_sources.append(
                {
                    "path": str(si_layout_path),
                    "sha256": sha256_file(si_layout_path),
                    **si_identity,
                }
            )
            records.extend(
                _layout_records(
                    document_id,
                    si_layout,
                    {},
                    document_role_override="SI",
                    known_labels=known_labels,
                    source_artifact=f"si_layout_{index}",
                    source_identity=si_identity,
                )
            )
        records = _dedupe(records)
        compound_registry = _compound_registry(semantics, records)
        reaction_registry = _reaction_registry(semantics, compound_registry, records)
        _synchronize_compound_memberships(compound_registry, reaction_registry)
        _attach_reaction_labels(records, reaction_registry)
        abbreviation_registry = _abbreviation_registry(semantics)
        condition_registry = _condition_registry(semantics)

        context.prepare()
        directory = context.artifact_dir / self.stage_id / "evidence_index"
        outputs = {
            "paper_evidence_index_jsonl": directory / "paper_evidence_index.jsonl",
            "compound_registry_json": directory / "compound_registry.json",
            "reaction_registry_json": directory / "reaction_registry.json",
            "abbreviation_registry_json": directory / "abbreviation_registry.json",
            "condition_registry_json": directory / "condition_registry.json",
            "index_manifest_json": directory / "index_manifest.json",
        }
        write_jsonl(outputs["paper_evidence_index_jsonl"], records)
        atomic_write_json(outputs["compound_registry_json"], {"document_id": document_id, "compounds": compound_registry})
        atomic_write_json(outputs["reaction_registry_json"], {"document_id": document_id, "reactions": reaction_registry})
        atomic_write_json(outputs["abbreviation_registry_json"], {"document_id": document_id, "abbreviations": abbreviation_registry})
        atomic_write_json(outputs["condition_registry_json"], {"document_id": document_id, "conditions": condition_registry})
        manifest = {
            "index_version": INDEX_VERSION, "document_id": document_id,
            "source_artifacts": {
                "document_layout": {"path": str(layout_path), "sha256": sha256_file(layout_path)},
                "chemical_semantics": {"path": str(semantics_path), "sha256": sha256_file(semantics_path)},
                "supporting_information_layouts": si_sources,
            },
            "record_counts": dict(sorted(Counter(record["evidence_type"] for record in records).items())),
            "recovered_reaction_count": sum(
                str(row.get("reaction_entity_id", "")).startswith("evidence-recovered-")
                for row in reaction_registry
            ),
            "content_hash": _index_content_hash(
                evidence_records=records,
                compound_registry=compound_registry,
                reaction_registry=reaction_registry,
                abbreviation_registry=abbreviation_registry,
                condition_registry=condition_registry,
            ),
        }
        atomic_write_json(outputs["index_manifest_json"], manifest)
        summary = Counter(record["evidence_type"] for record in records)
        status = ModuleStatus.SUCCESS if records else ModuleStatus.NO_DATA
        data = {
            "document_id": document_id, "source_document_layout_path": str(layout_path),
            "source_chemical_semantics_path": str(semantics_path),
            "source_si_layout_paths": [str(path) for path in si_layout_paths], "index_version": INDEX_VERSION,
            "evidence_records": records, "compound_registry": compound_registry, "reaction_registry": reaction_registry,
            "abbreviation_registry": abbreviation_registry, "condition_registry": condition_registry,
            "outputs": {name: str(path.resolve()) for name, path in outputs.items()},
            "status_summary": dict(sorted(summary.items())), "document_status": "INDEXED" if records else "NO_EVIDENCE",
        }
        provenance = [
            {
                "evidence_id": f"paper-index:{record['evidence_id']}", "producer": self.producer_module,
                "source_type": "PUBLIC_ARTIFACT_EVIDENCE", "source_ref": record["evidence_id"],
                "source_hash": record["content_hash"], "page": record["page"], "bbox": record["bbox"],
                "field_paths": ["data.evidence_records"],
                "notes": "Indexed existing public layout/semantic evidence; no PDF parser or model was invoked.",
            }
            for record in records
        ]
        return ModuleExecution(status=status, data=data, provenance=provenance, metrics={
            "evidence_count": len(records), "compound_entity_count": len(compound_registry),
            "reaction_entity_count": len(reaction_registry), "model_invocation_count": 0,
            "recovered_reaction_entity_count": sum(
                str(row.get("reaction_entity_id", "")).startswith("evidence-recovered-")
                for row in reaction_registry
            ),
        })


def _data(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise FileNotFoundError(f"Public input does not exist: {path}")
    value = load_json(path)
    if not isinstance(value, dict):
        raise ValueError(f"Public input must be a JSON object: {path}")
    payload = value.get("data") if isinstance(value.get("data"), dict) and isinstance(value.get("schema_name"), str) else value
    if not isinstance(payload, dict):
        raise ValueError(f"Public input has no object payload: {path}")
    return payload


def _same_document(layout: dict[str, Any], semantics: dict[str, Any]) -> str:
    identifiers = {str(value.get("document_id")) for value in (layout, semantics) if isinstance(value.get("document_id"), str) and value.get("document_id")}
    if len(identifiers) != 1:
        raise ValueError("document_layout and chemical_semantics must share one document_id")
    return identifiers.pop()


def _validated_si_identity(
    *,
    layout: dict[str, Any],
    main_layout: dict[str, Any],
    path: Path,
    seen_source_hashes: set[str],
) -> dict[str, str]:
    """Validate one explicitly associated SI source without equating its ID to the main PDF.

    Main articles and SI files have distinct source-hash-derived document IDs.
    The explicit ``--si-layout`` association is therefore the authority for
    paper membership, while the source identity itself must remain complete,
    internally consistent, unique, and different from the main source.
    """

    document_id = layout.get("document_id")
    source_sha256 = layout.get("source_sha256")
    source_file = layout.get("source_file")
    if not isinstance(document_id, str) or not document_id.strip():
        raise ValueError(f"SI layout is missing a non-empty document_id: {path}")
    if not isinstance(source_sha256, str) or not _SOURCE_SHA256.fullmatch(source_sha256):
        raise ValueError(f"SI layout is missing a valid source_sha256: {path}")
    if not isinstance(source_file, str) or not source_file.strip():
        raise ValueError(f"SI layout is missing a non-empty source_file: {path}")
    normalized_hash = source_sha256.casefold()
    if document_id.startswith("doc-") and document_id != f"doc-{normalized_hash[:16]}":
        raise ValueError(f"SI document_id does not match its source_sha256 convention: {path}")
    main_hash = main_layout.get("source_sha256")
    if isinstance(main_hash, str) and _SOURCE_SHA256.fullmatch(main_hash) and normalized_hash == main_hash.casefold():
        raise ValueError(f"SI source_sha256 duplicates the main article source: {path}")
    if normalized_hash in seen_source_hashes:
        raise ValueError(f"Duplicate SI source_sha256 supplied more than once: {path}")
    seen_source_hashes.add(normalized_hash)
    return {
        "source_document_id": document_id,
        "source_sha256": normalized_hash,
        "source_file": source_file,
        "association_authority": "EXPLICIT_CLI_SI_ASSOCIATION",
    }


def _semantic_evidence_links(semantics: dict[str, Any]) -> tuple[dict[str, set[str]], dict[str, set[str]], dict[str, str]]:
    labels: dict[str, set[str]] = defaultdict(set)
    reactions: dict[str, set[str]] = defaultdict(set)
    kinds: dict[str, str] = {}
    for mention in semantics.get("compound_mentions", []):
        if isinstance(mention, dict) and isinstance(mention.get("evidence_ref"), str) and isinstance(mention.get("compound_label"), str):
            labels[mention["evidence_ref"]].add(mention["compound_label"])
            kinds.setdefault(mention["evidence_ref"], "COMPOUND_LABEL")
    for event in semantics.get("explicit_reaction_events", semantics.get("reaction_events", [])):
        if not isinstance(event, dict):
            continue
        event_id = str(event.get("event_id") or "")
        for evidence_id in event.get("evidence_refs", []):
            if not isinstance(evidence_id, str):
                continue
            labels[evidence_id].update(str(value) for value in [*event.get("reactant_labels", []), *event.get("product_labels", [])] if isinstance(value, str))
            if event_id:
                reactions[evidence_id].add(event_id)
            kinds[evidence_id] = "REACTION_RELATION"
    for template in semantics.get("condition_templates", []):
        if isinstance(template, dict):
            for evidence_id in template.get("evidence_refs", []):
                if isinstance(evidence_id, str):
                    kinds.setdefault(evidence_id, "GENERAL_CONDITION")
    for definition in semantics.get("symbol_definitions", []):
        if isinstance(definition, dict):
            for evidence_id in definition.get("evidence_refs", []):
                if isinstance(evidence_id, str):
                    kinds.setdefault(evidence_id, "ABBREVIATION_DEFINITION")
    return labels, reactions, kinds


def _semantic_records(document_id: str, semantics: dict[str, Any], labels: dict[str, set[str]], reactions: dict[str, set[str]], kinds: dict[str, str]) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for source in semantics.get("evidence_records", []):
        if not isinstance(source, dict) or not isinstance(source.get("evidence_id"), str):
            continue
        evidence_id = source["evidence_id"]
        text = str(source.get("raw_text") or source.get("text") or "")
        normalized = {
            "source_block_id": source.get("source_block_id"), "block_type": source.get("block_type"),
            "source_type": source.get("source_type"), "selection_reasons": source.get("selection_reasons", []),
        }
        role = _document_role(str(source.get("block_type") or ""))
        records.append({
            "evidence_id": evidence_id, "evidence_type": kinds.get(evidence_id, "TEXT_BLOCK"), "document_role": role,
            "document_id": document_id, "page": source.get("page_number"), "bbox": source.get("bbox"), "text_span": text or None,
            "normalized_content": normalized, "compound_labels": sorted(labels.get(evidence_id, set())),
            "reaction_labels": sorted(reactions.get(evidence_id, set())), "extractor": "semantic_parser",
            "confidence": 1.0, "content_hash": sha256_value({"text": text, "normalized": normalized}),
            "provenance": {"source_block_id": source.get("source_block_id"), "source_evidence_id": evidence_id},
        })
    return records


def _layout_records(
    document_id: str,
    layout: dict[str, Any],
    labels: dict[str, set[str]],
    *,
    document_role_override: str | None = None,
    known_labels: set[str] | None = None,
    source_artifact: str = "document_layout",
    source_identity: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for page in layout.get("pages", []):
        if not isinstance(page, dict):
            continue
        page_number = page.get("page_number")
        for collection, evidence_type in (("text_blocks", "TEXT_BLOCK"), ("captions", "FIGURE_CAPTION"), ("table_blocks", "TABLE_ROW"), ("figure_blocks", "STRUCTURE_REGION")):
            for block in page.get(collection, []):
                if not isinstance(block, dict) or not isinstance(block.get("block_id"), str):
                    continue
                text = block.get("content") if isinstance(block.get("content"), str) else None
                block_labels = set(labels.get(block["block_id"], set()))
                if text and known_labels:
                    block_labels.update(label for label in known_labels if re.search(rf"(?<![A-Za-z0-9]){re.escape(label)}(?![A-Za-z0-9])", text))
                source_relations = _source_relation_rows(text) if text else []
                for relation in source_relations:
                    block_labels.update(relation["reactant_labels"])
                    block_labels.update(relation["product_labels"])
                references = display_references(text) if text else None
                normalized = {
                    "source_block_id": block["block_id"], "block_type": block.get("block_type"),
                    "source_type": block.get("source_type"), "source_artifact": source_artifact,
                    "reaction_relations": source_relations,
                    "display_refs": (
                        [*references.figures, *references.tables]
                        if references is not None
                        else []
                    ),
                    "source_document": dict(source_identity) if source_identity is not None else None,
                }
                evidence_id = f"layout-{sha256_value({'document_id': document_id, 'source_artifact': source_artifact, 'page': page_number, 'block': block['block_id'], 'kind': evidence_type})[:20]}"
                resolved_evidence_type = "SI_SYNTHESIS_RECORD" if document_role_override == "SI" and evidence_type == "TEXT_BLOCK" else evidence_type
                records.append({
                    "evidence_id": evidence_id, "evidence_type": resolved_evidence_type,
                    "document_role": document_role_override or _document_role(str(block.get("block_type") or collection)),
                    "document_id": document_id, "page": page_number if isinstance(page_number, int) else None,
                    "bbox": block.get("bbox") if isinstance(block.get("bbox"), list) else None, "text_span": text,
                    "normalized_content": normalized, "compound_labels": sorted(block_labels), "reaction_labels": [],
                    "extractor": "document_layout", "confidence": float(block.get("confidence")) if isinstance(block.get("confidence"), (int, float)) else 1.0,
                    "content_hash": sha256_value({"text": text, "normalized": normalized}),
                    "provenance": {
                        "source_block_id": block["block_id"],
                        "layout_page": page_number,
                        **(source_identity or {}),
                    },
                })
    return records


def _display_ref_values(text: str) -> list[str]:
    references = display_references(text)
    return list(dict.fromkeys([*references.figures, *references.tables]))


def _pure_display_reference_sentence(text: str) -> list[str] | None:
    """Return display IDs only when the whole sentence is a display pointer."""

    displays = _display_ref_values(text)
    if not displays:
        return None
    residue = _DISPLAY_REFERENCE_TOKEN.sub("", text)
    residue = _ENTRY_REFERENCE_TOKEN.sub("", residue)
    residue = re.sub(r"[\s,;:.()\[\]]+", "", residue)
    return displays if not residue else None


def _source_relation_rows(text: str) -> list[dict[str, Any]]:
    """Extract relations with a source-span-local, fail-closed display binding."""

    extractor = ReactionRelationExtractor()
    sentences = sentence_spans(text)
    sentence_index_by_span = {
        (start, end): index
        for index, (_sentence, start, end) in enumerate(sentences)
    }
    rows: list[dict[str, Any]] = []
    for relation in extractor.extract(text):
        spans = tuple(
            (start, end)
            for start, end in relation.evidence_spans
            if isinstance(start, int)
            and not isinstance(start, bool)
            and isinstance(end, int)
            and not isinstance(end, bool)
            and 0 <= start < end <= len(text)
        )
        if not spans:
            continue
        evidence_text = " ".join(text[start:end].strip() for start, end in spans)
        display_candidates = _display_ref_values(evidence_text)
        if len(display_candidates) == 1:
            bound_display = display_candidates[0]
            binding_status = "RELATION_EVIDENCE_EXPLICIT"
        elif len(display_candidates) > 1:
            bound_display = None
            binding_status = "AMBIGUOUS_MULTIPLE_DISPLAY_REFS"
        else:
            bound_display = None
            binding_status = "NO_DISPLAY_REF"
            last_sentence_index = sentence_index_by_span.get(max(spans, key=lambda item: item[1]))
            if last_sentence_index is not None and last_sentence_index + 1 < len(sentences):
                adjacent_text = sentences[last_sentence_index + 1][0]
                adjacent_displays = _pure_display_reference_sentence(adjacent_text)
                if adjacent_displays is not None:
                    display_candidates = adjacent_displays
                    if len(adjacent_displays) == 1:
                        bound_display = adjacent_displays[0]
                        binding_status = "ADJACENT_DISPLAY_ONLY_SENTENCE"
                    else:
                        binding_status = "AMBIGUOUS_MULTIPLE_DISPLAY_REFS"
        source_start = min(start for start, _end in spans)
        source_end = max(end for _start, end in spans)
        rows.append(
            {
                "reactant_labels": list(relation.reactant_labels),
                "product_labels": list(relation.product_labels),
                "rule": relation.rule,
                "coreference_expected": relation.coreference_expected,
                "source_span": [source_start, source_end],
                "source_spans": [[start, end] for start, end in spans],
                "source_text": text[source_start:source_end],
                "display_refs": [bound_display] if bound_display is not None else [],
                "display_ref_candidates": display_candidates,
                "display_binding_status": binding_status,
            }
        )
    return sorted(rows, key=lambda row: (row["source_span"], row["reactant_labels"], row["product_labels"]))


def _document_role(block_type: str) -> str:
    upper = block_type.upper()
    if "CAPTION" in upper:
        return "caption"
    if "TABLE" in upper:
        return "table"
    if "SCHEME" in upper:
        return "scheme"
    if "FIGURE" in upper or "IMAGE" in upper:
        return "figure"
    return "main_text"


def _dedupe(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[tuple[object, ...]] = set()
    result: list[dict[str, Any]] = []
    for record in records:
        key = (record["evidence_type"], record["document_role"], record["page"], tuple(record["bbox"] or []), record["content_hash"])
        if key not in seen:
            seen.add(key)
            result.append(record)
    return sorted(result, key=lambda item: (item["page"] or 0, item["evidence_id"]))


def _entity_id(label: str) -> str:
    match = re.fullmatch(r"(\d+)([A-Za-z]+)?", label.strip())
    if match:
        suffix = (match.group(2) or "").lower()
        return f"cmp_{int(match.group(1)):03d}{suffix}"
    normalized = re.sub(r"[^a-z0-9]+", "_", label.casefold()).strip("_")
    return f"cmp_{normalized or sha256_value(label)[:12]}"


def _compound_registry(semantics: dict[str, Any], records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    sources: dict[str, dict[str, Any]] = {}
    for row in semantics.get("compound_registry", []):
        if isinstance(row, dict) and isinstance(row.get("compound_label"), str):
            sources[row["compound_label"]] = row
    for record in records:
        for label in record["compound_labels"]:
            sources.setdefault(label, {"compound_label": label, "evidence_refs": []})
    events = [row for row in semantics.get("explicit_reaction_events", semantics.get("reaction_events", [])) if isinstance(row, dict)]
    result: list[dict[str, Any]] = []
    for label, source in sorted(sources.items(), key=lambda item: item[0].casefold()):
        refs = {str(value) for value in source.get("evidence_refs", []) if isinstance(value, str)}
        refs.update(record["evidence_id"] for record in records if label in record["compound_labels"])
        roles: set[str] = set()
        memberships: set[str] = set()
        for event in events:
            event_id = event.get("event_id")
            if label in event.get("reactant_labels", []):
                roles.add("REACTANT")
                if isinstance(event_id, str): memberships.add(event_id)
            if label in event.get("product_labels", []):
                roles.add("PRODUCT")
                if isinstance(event_id, str): memberships.add(event_id)
        has_si_definition = any(
            record["evidence_id"] in refs and record["document_role"] == "SI"
            for record in records
        )
        result.append({
            "compound_entity_id": _entity_id(label), "labels": [label], "names": [], "structure_regions": [],
            "smiles_candidates": [], "roles": sorted(roles), "reaction_memberships": sorted(memberships),
            "definition_evidence_ids": sorted(refs),
            "status": "SI_DEFINED" if has_si_definition else ("TEXT_LINKED" if refs else "LABEL_ONLY"),
        })
    return result


def _canonical_display_ref(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    match = re.search(r"\b(scheme|figure|table)\s*([0-9]+[A-Za-z]?)", value, re.I)
    if not match:
        return None
    return f"{match.group(1).casefold()}:{match.group(2).casefold()}"


def _index_content_hash(
    *,
    evidence_records: list[dict[str, Any]],
    compound_registry: list[dict[str, Any]],
    reaction_registry: list[dict[str, Any]],
    abbreviation_registry: list[dict[str, Any]],
    condition_registry: list[dict[str, Any]],
) -> str:
    """Bind every public registry that can influence a downstream consumer."""

    return sha256_value({
        "evidence_records": evidence_records,
        "compound_registry": compound_registry,
        "reaction_registry": reaction_registry,
        "abbreviation_registry": abbreviation_registry,
        "condition_registry": condition_registry,
    })


def _reaction_registry(
    semantics: dict[str, Any],
    compounds: list[dict[str, Any]],
    records: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    entity_by_label = {label: row["compound_entity_id"] for row in compounds for label in row["labels"]}
    templates = [row for row in semantics.get("condition_templates", []) if isinstance(row, dict)]
    records_by_id = {
        str(row["evidence_id"]): row
        for row in records
        if isinstance(row, dict) and isinstance(row.get("evidence_id"), str)
    }
    result: list[dict[str, Any]] = []
    represented_evidence: set[tuple[tuple[str, ...], tuple[str, ...], str]] = set()
    represented_source_blocks: set[tuple[tuple[str, ...], tuple[str, ...], str]] = set()
    for event in semantics.get("explicit_reaction_events", semantics.get("reaction_events", [])):
        if not isinstance(event, dict) or not isinstance(event.get("event_id"), str):
            continue
        refs = [str(value) for value in event.get("evidence_refs", []) if isinstance(value, str)]
        template = next((row for row in templates if any(ref in row.get("evidence_refs", []) for ref in refs)), None)
        status = "CONTRADICTED" if event.get("status") == "TEXT_RELATION_CONFLICT" else ("TEXT_CONFIRMED" if event.get("status") == "TEXT_CONFIRMED" else "TEXT_PARTIAL")
        row = {
            "reaction_entity_id": event["event_id"],
            "reactant_entities": [entity_by_label[label] for label in event.get("reactant_labels", []) if label in entity_by_label],
            "product_entities": [entity_by_label[label] for label in event.get("product_labels", []) if label in entity_by_label],
            "condition_evidence_ids": refs, "scene_id": None,
            "general_template_id": str(template.get("template_id") or template.get("condition_template_id")) if isinstance(template, dict) and (template.get("template_id") or template.get("condition_template_id")) else None,
            "status": status,
        }
        result.append(row)
        role_pair = (
            tuple(sorted(row["reactant_entities"])),
            tuple(sorted(row["product_entities"])),
        )
        for evidence_ref in refs:
            represented_evidence.add((*role_pair, evidence_ref))
            source_record = records_by_id.get(evidence_ref)
            source_block_id = _record_source_block_id(source_record)
            if source_block_id is not None:
                represented_source_blocks.add((*role_pair, source_block_id))

    # A failed semantic pass must not erase source-bound reaction evidence.
    # Recovered entries remain TEXT_PARTIAL and only establish an auditable
    # reaction universe.  They carry no SMILES and have no release authority.
    recovered: dict[
        tuple[tuple[str, ...], tuple[str, ...], str | None, str, tuple[int, ...]],
        dict[str, Any],
    ] = {}
    for record in records:
        if record.get("evidence_type") not in {
            "TEXT_BLOCK", "FIGURE_CAPTION", "TABLE_ROW", "SI_SYNTHESIS_RECORD",
        }:
            continue
        normalized = record.get("normalized_content")
        if not isinstance(normalized, dict):
            continue
        relations = normalized.get("reaction_relations")
        if not isinstance(relations, list):
            continue
        source_block_id = _record_source_block_id(record)
        for relation in relations:
            if not isinstance(relation, dict) or relation.get("coreference_expected") is True:
                continue
            # Printed Scheme/Figure/Table identifiers are document-local.
            # An explicitly associated SI is a different source document, so
            # its ``Scheme 1`` must never route a main-article ``Scheme 1``
            # without a separate, explicit cross-document identity artifact.
            scene_id = None if record.get("document_role") == "SI" else next(
                (
                    canonical
                    for value in relation.get("display_refs", [])
                    if (canonical := _canonical_display_ref(value)) is not None
                ),
                None,
            )
            reactant_labels = [str(value) for value in relation.get("reactant_labels", []) if isinstance(value, str)]
            product_labels = [str(value) for value in relation.get("product_labels", []) if isinstance(value, str)]
            reactants = tuple(sorted({entity_by_label[label] for label in reactant_labels if label in entity_by_label}))
            products = tuple(sorted({entity_by_label[label] for label in product_labels if label in entity_by_label}))
            if not reactants or not products:
                continue
            evidence_id = record.get("evidence_id")
            if not isinstance(evidence_id, str) or not evidence_id:
                continue
            role_pair = (reactants, products)
            if (*role_pair, evidence_id) in represented_evidence:
                continue
            if source_block_id is not None and (*role_pair, source_block_id) in represented_source_blocks:
                continue
            # Keep distinct source observations distinct.  Without an
            # explicit cross-source identity assertion, merging a main-text
            # transformation and an SI procedure would silently shrink the
            # coverage denominator.
            source_span = tuple(
                int(value)
                for value in relation.get("source_span", [])
                if isinstance(value, int) and not isinstance(value, bool)
            )
            signature = (reactants, products, scene_id, evidence_id, source_span)
            if signature not in recovered:
                recovered[signature] = {
                    "reaction_entity_id": "evidence-recovered-" + sha256_value({
                        "reactant_entities": reactants,
                        "product_entities": products,
                        "scene_id": scene_id,
                        "evidence_id": evidence_id,
                        "content_hash": record.get("content_hash"),
                        "source_span": source_span,
                    })[:20],
                    "reactant_entities": list(reactants),
                    "product_entities": list(products),
                    "condition_evidence_ids": [evidence_id],
                    "scene_id": scene_id,
                    "general_template_id": None,
                    "status": "TEXT_PARTIAL",
                }
    for row in recovered.values():
        row["condition_evidence_ids"] = sorted(row["condition_evidence_ids"])
        result.append(row)
    return result


def _record_source_block_id(record: object) -> str | None:
    if not isinstance(record, dict):
        return None
    normalized = record.get("normalized_content")
    if isinstance(normalized, dict) and isinstance(normalized.get("source_block_id"), str):
        return normalized["source_block_id"]
    provenance = record.get("provenance")
    if isinstance(provenance, dict) and isinstance(provenance.get("source_block_id"), str):
        return provenance["source_block_id"]
    return None


def _synchronize_compound_memberships(
    compounds: list[dict[str, Any]],
    reactions: list[dict[str, Any]],
) -> None:
    """Keep the bidirectional compound/reaction registry view consistent."""

    compounds_by_id = {
        str(row["compound_entity_id"]): row
        for row in compounds
        if isinstance(row, dict) and isinstance(row.get("compound_entity_id"), str)
    }
    for reaction in reactions:
        reaction_id = reaction.get("reaction_entity_id")
        if not isinstance(reaction_id, str) or not reaction_id:
            continue
        for field, role in (("reactant_entities", "REACTANT"), ("product_entities", "PRODUCT")):
            for entity_id in reaction.get(field, []):
                compound = compounds_by_id.get(str(entity_id))
                if compound is None:
                    continue
                roles = compound.setdefault("roles", [])
                memberships = compound.setdefault("reaction_memberships", [])
                if role not in roles:
                    roles.append(role)
                    roles.sort()
                if reaction_id not in memberships:
                    memberships.append(reaction_id)
                    memberships.sort()


def _attach_reaction_labels(records: list[dict[str, Any]], reactions: list[dict[str, Any]]) -> None:
    """Bind recovered universe IDs back to their exact source evidence."""

    record_by_id = {
        str(record["evidence_id"]): record
        for record in records
        if isinstance(record.get("evidence_id"), str)
    }
    for reaction in reactions:
        reaction_id = reaction.get("reaction_entity_id")
        if not isinstance(reaction_id, str) or not reaction_id:
            continue
        for evidence_id in reaction.get("condition_evidence_ids", []):
            record = record_by_id.get(str(evidence_id))
            if record is None:
                continue
            labels = record.setdefault("reaction_labels", [])
            if reaction_id not in labels:
                labels.append(reaction_id)
                labels.sort()


def _abbreviation_registry(semantics: dict[str, Any]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for index, row in enumerate(semantics.get("symbol_definitions", []), start=1):
        if not isinstance(row, dict):
            continue
        value = next((str(row[key]) for key in ("symbol", "token", "raw_symbol") if isinstance(row.get(key), str) and row.get(key)), None)
        if value is None:
            continue
        refs = [str(item) for item in row.get("evidence_refs", []) if isinstance(item, str)]
        result.append({"registry_id": f"abbr-{index:03d}", "value": value, "evidence_ids": refs, "status": str(row.get("status") or "OBSERVED")})
    return result


def _condition_registry(semantics: dict[str, Any]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for index, row in enumerate(semantics.get("condition_templates", []), start=1):
        if not isinstance(row, dict):
            continue
        template_id = str(row.get("template_id") or row.get("condition_template_id") or f"condition-{index:03d}")
        refs = [str(item) for item in row.get("evidence_refs", []) if isinstance(item, str)]
        result.append({"registry_id": template_id, "value": str(row.get("reaction_type") or "GENERAL_CONDITION"), "evidence_ids": refs, "status": str(row.get("status") or "CONFIRMED")})
    return result
