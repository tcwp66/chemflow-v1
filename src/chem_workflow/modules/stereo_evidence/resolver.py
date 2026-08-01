"""Append-only resolver for document-backed stereochemistry evidence.

This stage neither selects nor edits molecular graphs.  It compares the frozen
selected graph to minimal, label-bound current-paper evidence and publishes a
separate release recommendation for a later graph consumer.
"""

from __future__ import annotations

import base64
from collections import Counter
from dataclasses import dataclass
import json
from pathlib import Path
import re
import subprocess
from typing import Any, Protocol

from PIL import Image, UnidentifiedImageError

from chem_workflow.interfaces.base_module import BaseModule, ModuleExecution
from chem_workflow.io import atomic_write_json, load_json, sha256_file
from chem_workflow.schemas.stereo_evidence import SCHEMA_NAME, STEREO_EVIDENCE_SCHEMA
from chem_workflow.statuses.common import ModuleStatus


STEREO_EVIDENCE_RESOLVER_VERSION = "stereo-evidence-resolver-1.4.0"
_STEREO_TERMS = re.compile(
    r"(?i)(?:absolute\s+configuration|determined\s+by\s+x[\s-]?ray|confirmed\s+by\s+x[\s-]?ray|"
    r"x[\s-]?ray|assigned\s+as|configuration|enantiomer|diastereomer|optical\s+rotation|\[α\]|\bee\b|\bdr\b|known\s+compound|comparison\s+with|"
    r"\(\s*(?:\d+\s*)?[RS](?:[_\s]?a)?(?:\s*,\s*\d+\s*[RS])*\s*\)|"
    r"\b[RS](?:[_\s]?a)?\s+configuration\b|\b[EZ]\b)")
# Restrict this guardrail to alphanumeric compound labels. Bare numerals such
# as ``98`` in ``98% ee`` are experimental values, never competing labels.
_COMPOUND_TOKEN = re.compile(r"(?<![A-Za-z0-9])([A-Za-z]?\d+[A-Za-z]{1,2})(?![A-Za-z0-9])")


class StereoAuditor(Protocol):
    def audit(self, smiles: str) -> dict[str, Any]: ...

    def provenance_config(self) -> dict[str, object]: ...


class ImageStereoEvidenceAdapter:
    """Deterministic bridge to the prior source-first visual observation.

    This adapter intentionally does not try to derive R/S from pixels.  It
    verifies that the original structure crop remains decodable and accepts a
    geometry assertion only if the independent visual stage recorded a
    confirmed geometry observation. It never derives an absolute descriptor
    from pixels. Otherwise it emits an explicit unresolved observation for bounded Codex or
    human review.  That is safer than using line-shape heuristics to fabricate
    stereochemistry from a clipped crop.
    """

    def provenance_config(self) -> dict[str, object]:
        return {"name": "deterministic-image-stereo-evidence", "version": "1.3.0", "pixel_to_absolute_descriptor": "DISALLOWED"}

    def observe(self, visual: dict[str, Any] | None, structure_id: str) -> tuple[list[dict[str, Any]], bool]:
        if not isinstance(visual, dict):
            return [], False
        crop = _as_string(visual.get("structure_crop_path"))
        crop_ok = False
        if crop:
            try:
                with Image.open(Path(crop)) as image:
                    image.verify()
                crop_ok = True
            except (FileNotFoundError, UnidentifiedImageError, OSError, ValueError):
                crop_ok = False
        status = str(visual.get("stereo_review_status") or "STEREO_EVIDENCE_INSUFFICIENT")
        evidence_refs = visual.get("evidence_refs") if isinstance(visual.get("evidence_refs"), list) else []
        common = {
            "source_type": "VISUAL_STRUCTURE_REVIEW", "source_ref": str(visual.get("review_bundle_path") or crop or f"visual-review:{structure_id}"),
            "page": None, "block_id": None, "bbox": None, "evidence_text": "; ".join(str(value) for value in evidence_refs), "descriptor": None,
        }
        observations = visual.get("stereo_geometry_observations")
        if status == "STEREO_VISUAL_PASS" and isinstance(observations, list):
            confirmed = [
                item
                for item in observations
                if isinstance(item, dict)
                and item.get("status") == "CONFIRMED"
                and item.get("configuration_relation") == "SAME_CONFIGURATION"
                and isinstance(item.get("source_region"), list)
                and isinstance(item.get("render_region"), list)
                and item.get("source_mark") in {"SOLID_WEDGE", "HASHED_WEDGE", "PLAIN_DOUBLE_BOND", "CROSSED_DOUBLE_BOND"}
                and item.get("render_mark") in {"SOLID_WEDGE", "HASHED_WEDGE", "PLAIN_DOUBLE_BOND", "CROSSED_DOUBLE_BOND"}
            ]
            if crop_ok and confirmed:
                result: list[dict[str, Any]] = []
                for item in confirmed:
                    geometry = str(item.get("geometry_type") or item.get("type") or "WEDGE_HASH").upper()
                    evidence_type = "IMAGE_DOUBLE_BOND_GEOMETRY" if geometry in {"DOUBLE_BOND", "EZ", "E_Z"} else "IMAGE_WEDGE_HASH"
                    descriptor = _as_string(item.get("descriptor"))
                    raw_confidence = item.get("confidence", 0.9)
                    confidence = raw_confidence if isinstance(raw_confidence, (int, float)) and not isinstance(raw_confidence, bool) else 0.9
                    relationship = str(item.get("local_relationship_description") or "")
                    source_mark = str(item.get("source_mark"))
                    render_mark = str(item.get("render_mark"))
                    result.append({**common, "evidence_type": evidence_type, "bbox": item["source_region"], "evidence_text": f"{relationship}; source_mark={source_mark}; render_mark={render_mark}; configuration_relation=SAME_CONFIGURATION", "descriptor": descriptor.upper() if descriptor else None, "confidence": max(0.0, min(1.0, float(confidence))), "binding": "STEREO_LABEL_BOUND"})
                return result, False
        # A source-coordinate graph is a crop-bound visual observation.  It
        # is eligible only when the preceding visual-review stage accepted
        # that source graph and both a local wedge/hash and RDKit stereo mark
        # were retained.  Crucially, it carries no R/S descriptor: RDKit may
        # assign CIP only after this evidence confirms that the source drawing
        # contains the corresponding stereochemical mark.
        source_graph_audit = visual.get("programmatic_connectivity_audit")
        source_observations = source_graph_audit.get("source_stereo_observations") if isinstance(source_graph_audit, dict) else None
        if (
            crop_ok
            and isinstance(source_graph_audit, dict)
            and source_graph_audit.get("status") == "PROGRAMMATIC_SOURCE_GRAPH_PASS"
            and source_graph_audit.get("stereo_model_pass") is True
            and visual.get("review_status") == "VISUAL_REVIEW_PASS"
            and isinstance(source_observations, list)
        ):
            accepted = [
                item
                for item in source_observations
                if isinstance(item, dict)
                and item.get("source_mark") in {"SOLID_WEDGE", "HASHED_WEDGE"}
                and isinstance(item.get("source_region"), list)
                and len(item["source_region"]) == 4
                and all(isinstance(value, (int, float)) and not isinstance(value, bool) for value in item["source_region"])
                and isinstance(item.get("confidence"), (int, float))
                and not isinstance(item.get("confidence"), bool)
                and float(item["confidence"]) >= 0.80
            ]
            if accepted:
                source_ref = str(visual.get("structure_crop_path") or visual.get("review_bundle_path") or crop or f"visual-review:{structure_id}")
                result = []
                for item in accepted:
                    result.append(
                        {
                            "source_type": "PROGRAMMATIC_SOURCE_GRAPH_AUDIT",
                            "source_ref": source_ref,
                            "page": None,
                            "block_id": None,
                            "bbox": item["source_region"],
                            "evidence_text": (
                                "crop-bound source-coordinate graph observed "
                                f"{item['source_mark']} at atom indices {item.get('source_atom_indices')}; "
                                "the accepted visual stage retained an RDKit stereo marking; "
                                "no absolute descriptor was derived from pixels"
                            ),
                            "descriptor": None,
                            "confidence": max(0.0, min(1.0, float(item["confidence"]))),
                            "evidence_type": "IMAGE_WEDGE_HASH",
                            "binding": "STEREO_LABEL_BOUND",
                        }
                    )
                return result, False
        # A declared visual pass is never reconstructed from a missing crop.
        # `unresolved=True` is a deterministic trigger for a review package.
        return [{**common, "evidence_type": "NO_STEREO_EVIDENCE", "confidence": 0.0, "binding": "NO_STEREO_LABEL_BINDING"}], True


class JsonCommandStereoAuditor:
    """Pinned RDKit-only audit/render process; it has no SMILES rewrite API."""

    def __init__(self, command: tuple[str, ...], *, timeout_seconds: int = 60) -> None:
        if not command:
            raise ValueError("A fixed RDKit stereo-audit command is required.")
        self.command = command
        self.timeout_seconds = timeout_seconds

    def provenance_config(self) -> dict[str, object]:
        return {"command": list(self.command), "timeout_seconds": self.timeout_seconds, "operation": "audit_stereo"}

    def audit(self, smiles: str) -> dict[str, Any]:
        request = {"operation": "audit_stereo", "canonical_smiles": smiles, "width": 900, "height": 650}
        try:
            completed = subprocess.run(
                list(self.command), input=json.dumps(request, ensure_ascii=False).encode("utf-8"), stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, check=False, timeout=self.timeout_seconds,
            )
        except subprocess.TimeoutExpired:
            return {"status": "FAILED", "error_code": "RDKIT_STEREO_AUDIT_TIMEOUT", "error_message": f"RDKit stereo audit exceeded {self.timeout_seconds} seconds."}
        if completed.returncode != 0:
            message = (completed.stderr or completed.stdout or b"RDKit stereo audit failed.").decode("utf-8", errors="replace").strip()[:500]
            return {"status": "FAILED", "error_code": "RDKIT_STEREO_AUDIT_RUNNER_FAILED", "error_message": message}
        try:
            value = json.loads(completed.stdout.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            value = None
        if not isinstance(value, dict):
            return {"status": "FAILED", "error_code": "RDKIT_STEREO_AUDIT_INVALID_OUTPUT", "error_message": "RDKit stereo audit did not return a JSON object."}
        return value


@dataclass(frozen=True)
class StereoEvidenceSettings:
    document_layout_path: Path
    chemical_semantics_path: Path
    multimodal_mapping_path: Path
    resolved_structures_path: Path
    validated_structures_path: Path
    visual_structure_review_path: Path
    reaction_topology_path: Path | None = None
    scope_semantics_path: Path | None = None
    si_document_layout_paths: tuple[Path, ...] = ()
    # Deprecated compatibility input. New callers provide SI layouts rather
    # than raw SI text; neither path type may point to a raw PDF.
    si_text_paths: tuple[Path, ...] = ()
    structure_ids: tuple[str, ...] = ()
    require_complete_stereo_for_graph: bool = True


def _read_data(path: Path) -> dict[str, Any]:
    value = load_json(path)
    if not isinstance(value, dict):
        raise ValueError(f"Expected JSON object: {path}")
    data = value.get("data", value)
    if not isinstance(data, dict):
        raise ValueError(f"Expected artifact public data: {path}")
    return data


def _safe_name(value: str) -> str:
    return "".join(char if char.isalnum() or char in {"-", "_"} else "_" for char in value)


def _as_string(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _unique(values: list[str]) -> list[str]:
    return list(dict.fromkeys(value for value in values if value))


def _normalize_label(value: str) -> str:
    return re.sub(r"\s+", "", value).lower()


def _label_pattern(label: str) -> re.Pattern[str]:
    escaped = re.escape(label)
    spaced = r"\s*".join(re.escape(character) for character in label)
    return re.compile(rf"(?<![A-Za-z0-9])(?:{escaped}|{spaced})(?![A-Za-z0-9])", re.IGNORECASE)


def _clean_text(value: str) -> str:
    value = re.sub(r"<[^>]+>", " ", value)
    return re.sub(r"\s+", " ", value).strip()


def _layout_block_rows(layout: dict[str, Any], *, source_prefix: str, source_type_override: str | None = None) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for page in layout.get("pages", []):
        if not isinstance(page, dict):
            continue
        page_number = page.get("page_number") if isinstance(page.get("page_number"), int) else None
        for key in ("text_blocks", "captions", "table_blocks"):
            for block in page.get(key, []):
                if not isinstance(block, dict):
                    continue
                text = _as_string(block.get("content"))
                if text:
                    rows.append({"source_type": source_type_override or str(block.get("source_type") or key.upper()), "source_ref": f"{source_prefix}:{block.get('block_id') or key}", "page": page_number, "block_id": _as_string(block.get("block_id")), "bbox": block.get("bbox") if isinstance(block.get("bbox"), list) else None, "text": _clean_text(text)})
    return rows


def _source_block_rows(
    layout: dict[str, Any],
    semantics: dict[str, Any],
    si_layouts: tuple[tuple[Path, dict[str, Any]], ...],
    si_paths: tuple[Path, ...],
) -> list[dict[str, Any]]:
    # All text evidence comes from public document layout or semantic artifacts;
    # this stage never opens a source PDF or asks a model to read a whole paper.
    rows = _layout_block_rows(layout, source_prefix="document_layout")
    for item in semantics.get("evidence_records", []):
        if not isinstance(item, dict):
            continue
        text = _as_string(item.get("text"))
        if text:
                rows.append({"source_type": str(item.get("source_type") or "CHEMICAL_SEMANTICS"), "source_ref": str(item.get("evidence_id") or item.get("source_block_id") or "chemical_semantics"), "page": item.get("page_number") if isinstance(item.get("page_number"), int) else None, "block_id": _as_string(item.get("source_block_id")), "bbox": item.get("bbox") if isinstance(item.get("bbox"), list) else None, "text": _clean_text(text)})
    for si_path, si_layout in si_layouts:
        rows.extend(_layout_block_rows(si_layout, source_prefix=f"si_layout:{si_path.name}", source_type_override="SUPPORTING_INFORMATION"))
    for path in si_paths:
        if path.suffix.casefold() == ".json":
            try:
                raw = load_json(path)
            except Exception:
                continue
            candidates = _strings_from_json(raw)
        else:
            try:
                candidates = [path.read_text(encoding="utf-8", errors="replace")]
            except OSError:
                candidates = []
        for index, text in enumerate(candidates, start=1):
            clean = _clean_text(text)
            if clean:
                rows.append({"source_type": "SUPPORTING_INFORMATION", "source_ref": f"si:{path.name}:{index}", "page": None, "block_id": f"si-{path.stem}-{index}", "bbox": None, "text": clean})
    # Source text can be repeated in semantic evidence.  Preserve one locator
    # per text/source pair, avoiding duplicated evidence votes.
    seen: set[tuple[str, str]] = set()
    return [row for row in rows if not ((key := (row["source_ref"], row["text"])) in seen or seen.add(key))]


def _strings_from_json(value: object) -> list[str]:
    if isinstance(value, dict):
        result: list[str] = []
        for key, nested in value.items():
            if key in {"text", "content", "evidence_text", "name", "title"} and isinstance(nested, str):
                result.append(nested)
            else:
                result.extend(_strings_from_json(nested))
        return result
    if isinstance(value, list):
        return [item for nested in value for item in _strings_from_json(nested)]
    return []


def _descriptor_from_window(text: str, start: int, end: int, label: str, *, allow_systematic_name: bool) -> tuple[str | None, str | None]:
    """Return direct descriptor and evidence kind only when near target label."""
    window = text[max(0, start - 90): min(len(text), end + 90)]
    # A descriptor joined directly to target label is a systematic-name style
    # binding. This also avoids assigning the (R) in (R)-DTBM-GarPhos to 2a.
    direct_prefix = re.search(rf"\(\s*(R_?a|S_?a|R|S|E|Z)\s*\)\s*[-–]?\s*{_label_pattern(label).pattern}", text, re.IGNORECASE)
    direct_suffix = re.search(rf"{_label_pattern(label).pattern}\s*(?:was|is|as|,|;|:|\)){{0,3}}\s*(?:assigned\s+as\s+)?(?:the\s+)?\(\s*(R_?a|S_?a|R|S|E|Z)\s*\)", text, re.IGNORECASE)
    assignment = re.search(rf"{_label_pattern(label).pattern}.{{0,70}}?(?:assigned\s+as|configuration\s+(?:of|is)|was\s+the)\s*(?:the\s+)?(R_?a|S_?a|R|S|E|Z)\b", text, re.IGNORECASE)
    named_output = re.search(rf"{_label_pattern(label).pattern}.{{0,70}}?\bas\s+(?:the\s+)?\(\s*(R_?a|S_?a|R|S|E|Z)\s*\)\s*(?:isomer|enantiomer|product)\b", text, re.IGNORECASE)
    found = direct_prefix or direct_suffix or assignment or named_output
    if found:
        descriptor = next((group for group in found.groups() if isinstance(group, str) and group), None)
        if descriptor:
            descriptor = descriptor.replace("_", "").upper()
            return descriptor, "DIRECT"
    if allow_systematic_name:
        # SI headings commonly take the form ``2a: (S)-full systematic
        # name``.  Restrict it to a local heading-like window; this does not
        # permit a remote ligand descriptor to vote for the product.
        local = text[max(0, start - 10): min(len(text), end + 110)]
        systematic = re.search(r"\(\s*(R_?a|S_?a|R|S|E|Z)\s*\)\s*[-–]", local, re.IGNORECASE)
        local_labels = {_normalize_label(item.group(1)) for item in _COMPOUND_TOKEN.finditer(local)}
        if systematic and local_labels <= {_normalize_label(label)}:
            return systematic.group(1).replace("_", "").upper(), "SYSTEMATIC_NAME"
    # Do not use a naked R/S in the same paragraph. It could describe a ligand.
    del window
    return None, None


def _locant_assignments_from_window(
    text: str,
    start: int,
    end: int,
) -> list[dict[str, str]]:
    """Extract explicit locant-specific CIP claims local to one label.

    This parser deliberately handles only source-written assignments such as
    ``(1R,3R,5S)`` or ``(2E,4Z)``.  It does not infer an atom map from IUPAC
    numbering and therefore cannot itself choose SMILES ``@``/``@@`` tags.
    """

    local_start = max(0, start - 20)
    local_end = min(len(text), end + 180)
    local = text[local_start:local_end]
    candidates: list[list[dict[str, str]]] = []
    for group in re.finditer(r"\(([^()]*)\)", local):
        body = group.group(1)
        matches = re.findall(
            r"(?<![A-Za-z0-9])(\d+)\s*(R_?a|S_?a|R|S|E|Z)(?![A-Za-z])",
            body,
            flags=re.IGNORECASE,
        )
        if not matches:
            continue
        # Every non-separator character in the group must be accounted for;
        # this prevents percentages, citations, and compound labels from
        # becoming accidental stereochemical assignments.
        residue = re.sub(
            r"(?<![A-Za-z0-9])\d+\s*(?:R_?a|S_?a|R|S|E|Z)(?![A-Za-z])",
            "",
            body,
            flags=re.IGNORECASE,
        )
        if re.sub(r"[\s,;/]+", "", residue):
            continue
        candidates.append(
            [
                {
                    "source_locant": locant,
                    "descriptor": descriptor.replace("_", "").upper(),
                }
                for locant, descriptor in matches
            ]
        )
    # Competing local assignment groups are not silently merged.
    return candidates[0] if len(candidates) == 1 else []


def _evidence_type_for_descriptor(descriptor: str, source_type: str) -> str:
    base = descriptor.replace("_", "").upper()
    if source_type == "SUPPORTING_INFORMATION":
        return "SI_SYSTEMATIC_NAME"
    return {"R": "EXPLICIT_TEXT_R", "S": "EXPLICIT_TEXT_S", "E": "EXPLICIT_TEXT_E", "Z": "EXPLICIT_TEXT_Z", "RA": "EXPLICIT_TEXT_RA", "SA": "EXPLICIT_TEXT_SA"}.get(base, "NO_STEREO_EVIDENCE")


def _text_evidence_for_label(label: str | None, rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    if not label:
        return [], ["COMPOUND_LABEL_MISSING"]
    label_re = _label_pattern(label)
    evidence: list[dict[str, Any]] = []
    reasons: list[str] = []
    for row in rows:
        text = row["text"]
        if not _STEREO_TERMS.search(text):
            continue
        matches = list(label_re.finditer(text))
        if not matches:
            continue
        labels = {_normalize_label(item.group(1)) for item in _COMPOUND_TOKEN.finditer(text)}
        source_type = row["source_type"]
        for match in matches:
            assignments = _locant_assignments_from_window(
                text,
                match.start(),
                match.end(),
            )
            descriptor, direct = _descriptor_from_window(text, match.start(), match.end(), label, allow_systematic_name=source_type == "SUPPORTING_INFORMATION")
            is_xray = bool(re.search(r"(?i)(?:determined|confirmed|assigned).{0,50}x[\s-]?ray|x[\s-]?ray.{0,80}(?:configuration|structure)", text))
            if assignments:
                binding = "STEREO_LABEL_BOUND"
                descriptor = assignments[0]["descriptor"] if len(assignments) == 1 else None
                evidence_type = "XRAY_CONFIRMED" if is_xray else (
                    "SI_SYSTEMATIC_NAME"
                    if source_type == "SUPPORTING_INFORMATION"
                    else _evidence_type_for_descriptor(assignments[0]["descriptor"], source_type)
                )
                evidence.append({
                    "evidence_type": evidence_type,
                    "source_type": source_type,
                    "source_ref": row["source_ref"],
                    "page": row["page"],
                    "block_id": row["block_id"],
                    "bbox": row["bbox"],
                    "evidence_text": text,
                    "descriptor": descriptor,
                    "confidence": 0.99 if evidence_type == "XRAY_CONFIRMED" else 0.98,
                    "binding": binding,
                    "assignments": assignments,
                })
            elif descriptor:
                binding = "STEREO_LABEL_BOUND" if direct else "STEREO_LABEL_BINDING_AMBIGUOUS"
                evidence_type = "XRAY_CONFIRMED" if is_xray else _evidence_type_for_descriptor(descriptor, source_type)
                evidence.append({"evidence_type": evidence_type, "source_type": source_type, "source_ref": row["source_ref"], "page": row["page"], "block_id": row["block_id"], "bbox": row["bbox"], "evidence_text": text, "descriptor": descriptor, "confidence": 0.99 if evidence_type == "XRAY_CONFIRMED" and binding == "STEREO_LABEL_BOUND" else 0.98 if binding == "STEREO_LABEL_BOUND" else 0.4, "binding": binding})
                if binding != "STEREO_LABEL_BOUND":
                    reasons.append("STEREO_LABEL_BINDING_AMBIGUOUS")
            elif len(labels) > 1 and re.search(r"(?i)\(\s*(R_?a|S_?a|R|S|E|Z)\s*\)|\b[RS](?:[_\s]?a)?\s+configuration\b", text):
                # There is stereo wording, but no direct one-label relation.
                # Keep the ambiguity visible instead of assigning it by
                # nearest mention or paragraph order.
                local = text[max(0, match.start() - 40): min(len(text), match.end() + 100)]
                # ``(S)-4 ... from 2a`` explicitly describes product 4, not
                # 2a. It is not an ambiguity about 2a and must not create a
                # false review queue entry for the precursor.
                foreign_labeled_descriptor = re.search(rf"(?i)\(\s*(?:R_?a|S_?a|R|S|E|Z)\s*\)\s*[-–]\s*(?!{re.escape(label)}\b)\d+[A-Za-z]?", local)
                local_labels = {_normalize_label(item.group(1)) for item in _COMPOUND_TOKEN.finditer(local)}
                if not foreign_labeled_descriptor and len(local_labels) > 1:
                    evidence.append({"evidence_type": "NO_STEREO_EVIDENCE", "source_type": source_type, "source_ref": row["source_ref"], "page": row["page"], "block_id": row["block_id"], "bbox": row["bbox"], "evidence_text": text, "descriptor": None, "confidence": 0.25, "binding": "STEREO_LABEL_BINDING_AMBIGUOUS"})
                    reasons.append("STEREO_LABEL_BINDING_AMBIGUOUS")
            elif is_xray:
                # A target label plus X-ray wording is valuable, but without a
                # descriptor it cannot be compared to a graph or formally release.
                binding = "STEREO_LABEL_BOUND" if len(labels) == 1 else "STEREO_LABEL_BINDING_AMBIGUOUS"
                evidence.append({"evidence_type": "XRAY_CONFIRMED", "source_type": source_type, "source_ref": row["source_ref"], "page": row["page"], "block_id": row["block_id"], "bbox": row["bbox"], "evidence_text": text, "descriptor": None, "confidence": 0.85 if binding == "STEREO_LABEL_BOUND" else 0.35, "binding": binding})
            elif re.search(r"(?i)optical\s+rotation|\[α\]", text):
                local = text[max(0, match.start() - 50): min(len(text), match.end() + 100)]
                # A rotation value can only be attached if the target is not
                # syntactically a precursor ("from 2a") and no second label
                # competes in the local statement.
                local_labels = {_normalize_label(item.group(1)) for item in _COMPOUND_TOKEN.finditer(local)}
                precursor = bool(re.search(rf"(?i)(?:from|using)\s*{_label_pattern(label).pattern}", local))
                if not precursor and local_labels <= {_normalize_label(label)}:
                    evidence.append({"evidence_type": "OPTICAL_ROTATION_ONLY", "source_type": source_type, "source_ref": row["source_ref"], "page": row["page"], "block_id": row["block_id"], "bbox": row["bbox"], "evidence_text": text, "descriptor": None, "confidence": 0.5, "binding": "STEREO_LABEL_BOUND"})
            elif re.search(r"(?i)\bee\b", text):
                local = text[max(0, match.start() - 50): min(len(text), match.end() + 100)]
                local_labels = {_normalize_label(item.group(1)) for item in _COMPOUND_TOKEN.finditer(local)}
                precursor = bool(re.search(rf"(?i)(?:from|using)\s*{_label_pattern(label).pattern}", local))
                if not precursor and local_labels <= {_normalize_label(label)}:
                    evidence.append({"evidence_type": "EE_ONLY", "source_type": source_type, "source_ref": row["source_ref"], "page": row["page"], "block_id": row["block_id"], "bbox": row["bbox"], "evidence_text": text, "descriptor": None, "confidence": 0.4, "binding": "STEREO_LABEL_BOUND"})
    deduplicated: list[dict[str, Any]] = []
    seen: set[tuple[object, ...]] = set()
    for item in evidence:
        key = (item["evidence_type"], item["source_ref"], item["descriptor"], item["binding"])
        if key not in seen:
            seen.add(key)
            deduplicated.append(item)
    return deduplicated, _unique(reasons)


def _label_from_scope(segment_id: str, scope: dict[str, Any] | None) -> str | None:
    if not scope:
        return None
    values = {str(item.get("label")) for item in scope.get("instance_assignments", []) if isinstance(item, dict) and item.get("segment_id") == segment_id and isinstance(item.get("label"), str)}
    return next(iter(values)) if len(values) == 1 else None


def _structure_aliases(validated: dict[str, Any], resolved: dict[str, Any] | None, label: str | None) -> tuple[str, ...]:
    """Collect explicit identity aliases only; never synthesize a label.

    This allows a systematic name or registry alias to locate a nearby evidence
    block, while the final binding still requires the same direct syntax rules
    as a compound label. It deliberately does not use nearest textual mention.
    """
    aliases = [label or ""]
    for source in (validated, resolved or {}):
        for key in ("aliases", "compound_aliases", "systematic_names", "chemical_names"):
            value = source.get(key)
            if isinstance(value, list):
                aliases.extend(item.strip() for item in value if isinstance(item, str) and item.strip())
        for key in ("systematic_name", "chemical_name", "compound_name"):
            value = _as_string(source.get(key))
            if value:
                aliases.append(value)
    # Long names have a high false-positive risk in prose. They remain usable
    # only as an exact source-side alias and are not tokenized or generated.
    return tuple(_unique(aliases))


def _text_evidence_for_aliases(labels: tuple[str, ...], rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    evidence: list[dict[str, Any]] = []
    reasons: list[str] = []
    for label in labels:
        found, local_reasons = _text_evidence_for_label(label, rows)
        evidence.extend(found)
        reasons.extend(local_reasons)
        for row in rows:
            text = row["text"]
            if not _label_pattern(label).search(text):
                continue
            if re.search(r"(?i)\bdr\b", text):
                evidence.append({"evidence_type": "DR_ONLY", "source_type": row["source_type"], "source_ref": row["source_ref"], "page": row["page"], "block_id": row["block_id"], "bbox": row["bbox"], "evidence_text": text, "descriptor": None, "confidence": 0.4, "binding": "STEREO_LABEL_BOUND"})
            if re.search(r"(?i)(?:known\s+compound|comparison\s+with)", text):
                evidence.append({"evidence_type": "KNOWN_COMPOUND_COMPARISON", "source_type": row["source_type"], "source_ref": row["source_ref"], "page": row["page"], "block_id": row["block_id"], "bbox": row["bbox"], "evidence_text": text, "descriptor": None, "confidence": 0.5, "binding": "STEREO_LABEL_BOUND"})
    deduplicated: list[dict[str, Any]] = []
    seen: set[tuple[object, ...]] = set()
    for item in evidence:
        key = (item["evidence_type"], item["source_ref"], item.get("descriptor"), item["binding"])
        if key not in seen:
            seen.add(key)
            deduplicated.append(item)
    return deduplicated, _unique(reasons)


def _decode_render(audit: dict[str, Any], destination: Path) -> str | None:
    encoded = audit.get("png_base64")
    if not isinstance(encoded, str):
        return None
    try:
        data = base64.b64decode(encoded, validate=True)
    except Exception:
        return None
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(data)
    return str(destination.resolve())


class StereoEvidenceResolver(BaseModule):
    stage_id = "stereo_evidence"
    schema_name = SCHEMA_NAME
    output_schema = STEREO_EVIDENCE_SCHEMA
    public_artifact_filename = "stereo_evidence.json"

    def __init__(self, settings: StereoEvidenceSettings, *, auditor: StereoAuditor, image_adapter: ImageStereoEvidenceAdapter | None = None) -> None:
        self.settings = settings
        self.auditor = auditor
        self.image_adapter = image_adapter or ImageStereoEvidenceAdapter()

    def empty_data(self) -> dict[str, Any]:
        return {
            "document_id": "unavailable", "source_document_layout_path": "unavailable", "source_chemical_semantics_path": "unavailable", "source_multimodal_mapping_path": "unavailable",
            "source_resolved_structures_path": "unavailable", "source_validated_structures_path": "unavailable", "source_visual_structure_review_path": "unavailable",
            "source_reaction_topology_path": None, "source_scope_semantics_path": None, "source_si_document_layout_paths": [], "source_si_text_paths": [], "resolver_version": STEREO_EVIDENCE_RESOLVER_VERSION, "rdkit_backend": self.auditor.provenance_config(),
            "outputs": {"stereo_evidence": "unavailable", "stereo_review_queue": "unavailable", "review_bundles_dir": "unavailable", "stereo_renders_dir": "unavailable"},
            "records": [], "review_queue": [], "status_summary": {"NO_STEREO_TARGETS": 1}, "document_status": "NO_STEREO_TARGETS",
        }

    def execute(self, context, inputs: dict[str, dict[str, Any]]) -> ModuleExecution:
        del inputs
        paths: dict[str, Path] = {
            "layout": self.settings.document_layout_path.resolve(), "semantics": self.settings.chemical_semantics_path.resolve(), "mapping": self.settings.multimodal_mapping_path.resolve(),
            "resolved": self.settings.resolved_structures_path.resolve(), "validated": self.settings.validated_structures_path.resolve(), "visual": self.settings.visual_structure_review_path.resolve(),
        }
        if self.settings.reaction_topology_path is not None:
            paths["topology"] = self.settings.reaction_topology_path.resolve()
        if self.settings.scope_semantics_path is not None:
            paths["scope"] = self.settings.scope_semantics_path.resolve()
        for index, path in enumerate(self.settings.si_document_layout_paths):
            paths[f"si_layout_{index}"] = path.resolve()
        for index, path in enumerate(self.settings.si_text_paths):
            paths[f"si_{index}"] = path.resolve()
        for name, path in paths.items():
            if not path.is_file():
                raise FileNotFoundError(f"{name} input does not exist: {path}")
            if name.startswith("si_") and path.suffix.casefold() == ".pdf":
                raise ValueError("StereoEvidenceResolver accepts SI document_layout.json or extracted text artifacts, never a raw PDF.")
        source = {name: (_read_data(path) if path.suffix.casefold() == ".json" else {}) for name, path in paths.items() if not name.startswith("si_")}
        si_layouts = tuple((paths[name], _read_data(paths[name])) for name in paths if name.startswith("si_layout_"))
        document_ids = {str(data["document_id"]) for data in source.values() if isinstance(data.get("document_id"), str) and data["document_id"]}
        if len(document_ids) != 1:
            raise ValueError("Stereo-evidence inputs must share exactly one document_id.")
        document_id = document_ids.pop()
        blocks = _source_block_rows(source["layout"], source["semantics"], si_layouts, tuple(paths[key] for key in paths if key.startswith("si_") and not key.startswith("si_layout_")))
        resolved_by_id = {str(item["structure_id"]): item for item in source["resolved"].get("structures", []) if isinstance(item, dict) and isinstance(item.get("structure_id"), str)}
        visual_by_id = {str(item["structure_id"]): item for item in source["visual"].get("reviews", []) if isinstance(item, dict) and isinstance(item.get("structure_id"), str)}
        scope = source.get("scope")
        requested = set(self.settings.structure_ids)
        validated_rows = [item for item in source["validated"].get("validated_structures", source["validated"].get("structures", [])) if isinstance(item, dict) and isinstance(item.get("structure_id"), str)]
        if requested:
            validated_rows = [item for item in validated_rows if str(item["structure_id"]) in requested]
        context.prepare()
        artifact_dir = context.artifact_dir / self.stage_id
        bundles_dir = artifact_dir / "review_bundles"
        renders_dir = artifact_dir / "stereo_renders"
        output_paths = {"stereo_evidence": artifact_dir / "stereo_evidence.json", "stereo_review_queue": artifact_dir / "stereo_review_queue.json", "review_bundles_dir": bundles_dir, "stereo_renders_dir": renders_dir}
        records: list[dict[str, Any]] = []
        queue: list[dict[str, Any]] = []
        provenance: list[dict[str, Any]] = []
        issues: list[dict[str, Any]] = []
        for validated in sorted(validated_rows, key=lambda item: str(item["structure_id"])):
            record, item_provenance, item_issues = self._resolve_one(validated, resolved_by_id.get(str(validated["structure_id"])), visual_by_id.get(str(validated["structure_id"])), scope, blocks, bundles_dir, renders_dir)
            records.append(record)
            provenance.extend(item_provenance)
            issues.extend(item_issues)
            if not record["release_stereo"]:
                queue.append({"structure_id": record["structure_id"], "compound_label": record["compound_label"], "stereo_status": record["stereo_status"], "reasons": record["reasons"], "review_package_path": record["review_package_path"], "evidence_refs": record["evidence_refs"]})
        summary = Counter(item["stereo_status"] for item in records)
        summary["RELEASE_STEREO"] = sum(item["release_stereo"] for item in records)
        summary["RELEASE_TO_GRAPH"] = sum(item["release_to_graph"] for item in records)
        if not records:
            doc_status, module_status = "NO_STEREO_TARGETS", ModuleStatus.NO_DATA
        elif any(issue["code"].startswith("RDKIT_STEREO_AUDIT") for issue in issues):
            doc_status, module_status = "RDKIT_UNAVAILABLE", ModuleStatus.REVIEW_REQUIRED
        elif queue:
            doc_status, module_status = "REVIEW_REQUIRED", ModuleStatus.REVIEW_REQUIRED
        else:
            doc_status, module_status = "STEREO_EVIDENCE_COMPLETE", ModuleStatus.SUCCESS
        bare = {"document_id": document_id, "resolver_version": STEREO_EVIDENCE_RESOLVER_VERSION}
        atomic_write_json(output_paths["stereo_evidence"], {**bare, "records": records, "status_summary": dict(sorted(summary.items()))})
        atomic_write_json(output_paths["stereo_review_queue"], {**bare, "queue": queue})
        data = {
            "document_id": document_id, "source_document_layout_path": str(paths["layout"]), "source_chemical_semantics_path": str(paths["semantics"]), "source_multimodal_mapping_path": str(paths["mapping"]),
            "source_resolved_structures_path": str(paths["resolved"]), "source_validated_structures_path": str(paths["validated"]), "source_visual_structure_review_path": str(paths["visual"]),
            "source_reaction_topology_path": str(paths["topology"]) if "topology" in paths else None, "source_scope_semantics_path": str(paths["scope"]) if "scope" in paths else None,
            "source_si_document_layout_paths": [str(paths[key]) for key in paths if key.startswith("si_layout_")], "source_si_text_paths": [str(paths[key]) for key in paths if key.startswith("si_") and not key.startswith("si_layout_")],
            "resolver_version": STEREO_EVIDENCE_RESOLVER_VERSION, "rdkit_backend": self.auditor.provenance_config(),
            "outputs": {key: str(value.resolve()) for key, value in output_paths.items()}, "records": records, "review_queue": queue, "status_summary": dict(sorted(summary.items())), "document_status": doc_status,
        }
        return ModuleExecution(status=module_status, data=data, provenance=provenance, issues=issues, metrics={"candidate_count": len(records), "release_stereo_count": sum(item["release_stereo"] for item in records), "review_queue_count": len(queue), "relevant_text_block_count": len(blocks)})

    def _resolve_one(self, validated: dict[str, Any], resolved: dict[str, Any] | None, visual: dict[str, Any] | None, scope: dict[str, Any] | None, text_rows: list[dict[str, Any]], bundles_dir: Path, renders_dir: Path) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
        structure_id = str(validated["structure_id"])
        segment_id = str(validated.get("segment_id") or structure_id)
        label = _as_string(validated.get("compound_label")) or _as_string((resolved or {}).get("compound_label")) or _label_from_scope(segment_id, scope)
        aliases = _structure_aliases(validated, resolved, label)
        smiles = _as_string(validated.get("canonical_smiles_isomeric"))
        evidence_refs = _unique([*(str(item) for item in validated.get("evidence_refs", []) if isinstance(item, str)), *(str(item) for item in (visual or {}).get("evidence_refs", []) if isinstance(item, str))]) or [f"stereo-evidence:{structure_id}"]
        audit = self.auditor.audit(smiles or "")
        issues: list[dict[str, Any]] = []
        if audit.get("status") != "SUCCESS":
            issues.append({"code": str(audit.get("error_code") or "RDKIT_STEREO_AUDIT_FAILED"), "message": str(audit.get("error_message") or "RDKit stereo audit failed."), "severity": "ERROR", "details": {"structure_id": structure_id}})
            audit = {"status": "FAILED", "potential_stereocenters": [], "assigned_stereocenters": [], "unassigned_stereocenters": [], "double_bonds": [], "stereo_type": "UNKNOWN"}
        text_evidence, text_reasons = _text_evidence_for_aliases(aliases, text_rows)
        image_evidence, image_unresolved = self.image_adapter.observe(visual, structure_id)
        si_evidence = [item for item in text_evidence if item["source_type"] == "SUPPORTING_INFORMATION"]
        xray_evidence = [item for item in text_evidence if item["evidence_type"] == "XRAY_CONFIRMED"]
        all_text = text_evidence
        document_assignments: list[dict[str, str]] = []
        assignment_keys: set[tuple[str, str, str]] = set()
        for item in all_text:
            if item.get("binding") != "STEREO_LABEL_BOUND":
                continue
            for assignment in item.get("assignments", []):
                if not isinstance(assignment, dict):
                    continue
                locant = _as_string(assignment.get("source_locant"))
                descriptor = _as_string(assignment.get("descriptor"))
                if not locant or not descriptor:
                    continue
                key = (locant, descriptor.upper(), str(item["source_ref"]))
                if key in assignment_keys:
                    continue
                assignment_keys.add(key)
                document_assignments.append({
                    "source_locant": locant,
                    "descriptor": descriptor.upper(),
                    "evidence_ref": str(item["source_ref"]),
                })
        document_assignments.sort(
            key=lambda item: (
                int(item["source_locant"]) if item["source_locant"].isdigit() else 10**9,
                item["source_locant"],
                item["descriptor"],
                item["evidence_ref"],
            )
        )
        bound_descriptors = {str(item["descriptor"]).upper() for item in all_text if item["binding"] == "STEREO_LABEL_BOUND" and isinstance(item.get("descriptor"), str)}
        bound_evidence = [*all_text, *image_evidence]
        binding_status = "STEREO_LABEL_BOUND" if bound_descriptors or any(item["binding"] == "STEREO_LABEL_BOUND" for item in bound_evidence) else "STEREO_LABEL_BINDING_AMBIGUOUS" if any(item["binding"] == "STEREO_LABEL_BINDING_AMBIGUOUS" for item in bound_evidence) else "NO_STEREO_LABEL_BINDING"
        document_descriptor = next(iter(bound_descriptors)) if len(bound_descriptors) == 1 else None
        rdkit_stereo_assignments = [
            {
                "atom_index": int(item["atom_index"]),
                "descriptor": str(item["descriptor"]).upper(),
            }
            for item in audit.get("assigned_stereocenters", [])
            if isinstance(item, dict)
            and isinstance(item.get("atom_index"), int)
            and str(item.get("descriptor")).upper() in {"R", "S"}
        ]
        rdkit_stereo_assignments.extend(
            {
                "atom_index": int(item["bond_index"]),
                "descriptor": str(item["descriptor"]).upper(),
            }
            for item in audit.get("double_bonds", [])
            if isinstance(item, dict)
            and isinstance(item.get("bond_index"), int)
            and str(item.get("descriptor")).upper() in {"E", "Z"}
        )
        rdkit_stereo_assignments.sort(key=lambda item: (item["atom_index"], item["descriptor"]))
        rdkit_descriptors = [item["descriptor"] for item in rdkit_stereo_assignments]
        # Aggregate descriptor compatibility is safe only for one center.
        rdkit_descriptor = rdkit_descriptors[0] if len(rdkit_descriptors) == 1 else None
        explicit_targets = next(
            (
                value
                for value in (
                    validated.get("stereo_cip_targets"),
                    (resolved or {}).get("stereo_cip_targets"),
                )
                if isinstance(value, list)
            ),
            [],
        )
        descriptor_match: bool | None = None
        assignment_mapping_status = "NOT_APPLICABLE"
        if len(document_assignments) == 1 and len(rdkit_stereo_assignments) == 1:
            descriptor_match = (
                document_assignments[0]["descriptor"]
                == rdkit_stereo_assignments[0]["descriptor"]
            )
            assignment_mapping_status = "UNIQUE_SINGLE_CENTER_MATCH"
            document_descriptor = document_assignments[0]["descriptor"]
            rdkit_descriptor = rdkit_stereo_assignments[0]["descriptor"]
        elif document_assignments:
            mapped_targets = {
                (str(item.get("source_locant")), int(item["atom_index"])): str(item.get("descriptor")).upper()
                for item in explicit_targets
                if isinstance(item, dict)
                and isinstance(item.get("atom_index"), int)
                and _as_string(item.get("source_locant"))
                and str(item.get("descriptor")).upper() in {"R", "S", "E", "Z"}
            }
            document_by_locant = {
                item["source_locant"]: item["descriptor"]
                for item in document_assignments
            }
            actual_by_atom = {
                item["atom_index"]: item["descriptor"]
                for item in rdkit_stereo_assignments
            }
            covered_locants = {locant for locant, _ in mapped_targets}
            if mapped_targets and covered_locants == set(document_by_locant):
                descriptor_match = all(
                    document_by_locant[locant] == target_descriptor
                    and actual_by_atom.get(atom_index) == target_descriptor
                    for (locant, atom_index), target_descriptor in mapped_targets.items()
                )
                assignment_mapping_status = (
                    "EXPLICIT_LOCANT_ATOM_MAP_MATCH"
                    if descriptor_match
                    else "EXPLICIT_LOCANT_ATOM_MAP_CONFLICT"
                )
            else:
                assignment_mapping_status = "LOCANT_ATOM_MAP_REQUIRED"
        elif document_descriptor is not None and rdkit_descriptor is not None:
            descriptor_match = document_descriptor == rdkit_descriptor
        potential_count = len(audit.get("potential_stereocenters", [])) if isinstance(audit.get("potential_stereocenters"), list) else 0
        assigned_count = len(audit.get("assigned_stereocenters", [])) if isinstance(audit.get("assigned_stereocenters"), list) else 0
        unassigned_count = len(audit.get("unassigned_stereocenters", [])) if isinstance(audit.get("unassigned_stereocenters"), list) else 0
        stereo_type = str(audit.get("stereo_type") or "UNKNOWN")
        if document_descriptor in {"RA", "SA"}:
            stereo_type = "AXIAL"
        if str(validated.get("component_type") or "").upper() in {"METAL_COMPLEX", "COORDINATION_COMPLEX"}:
            stereo_type = "COORDINATION"
        reasons = list(text_reasons)
        release_stereo = False
        has_document_stereo_claim = any(item["evidence_type"] != "NO_STEREO_EVIDENCE" for item in all_text)
        has_confirmed_image_geometry = any(item["evidence_type"] in {"IMAGE_WEDGE_HASH", "IMAGE_DOUBLE_BOND_GEOMETRY"} and item["binding"] == "STEREO_LABEL_BOUND" for item in image_evidence)
        has_rdkit_stereo_risk = potential_count > 0 or bool(audit.get("double_bonds")) or bool(audit.get("potential_double_bonds"))
        upstream_stereo_conflict = any(
            "STEREO_CONFLICT" in str(value).upper() or "OCSR_STEREO_CONFLICT" in str(value).upper()
            for source in (validated, resolved or {})
            for value in (source.get("stereo_status"), source.get("ocsr_stereo_status"), source.get("candidate_agreement_status"))
            if value is not None
        )
        if audit.get("status") != "SUCCESS":
            stereo_status, evidence_status = "HUMAN_REVIEW_REQUIRED", "EVIDENCE_INSUFFICIENT"
            reasons.append("RDKIT_STEREO_AUDIT_FAILED")
        elif stereo_type == "NONE" and not has_rdkit_stereo_risk and not upstream_stereo_conflict and not has_document_stereo_claim and not has_confirmed_image_geometry:
            # This is a positive audited conclusion: no stereo-relevant graph
            # or document/image declaration exists, so a separate stereo
            # review is not applicable rather than silently skipped.
            stereo_status, evidence_status, release_stereo = "STEREO_NOT_APPLICABLE", "NO_EVIDENCE", True
            reasons.append("NO_STEREO_RISK_DETECTED")
        elif stereo_type == "COORDINATION":
            stereo_status, evidence_status = "COORDINATION_STEREO_UNRESOLVED", "EVIDENCE_INSUFFICIENT"
            reasons.append("COORDINATION_STEREO_EXTERNAL_REPRESENTATION_REQUIRED")
        elif document_descriptor in {"RA", "SA"}:
            stereo_status, evidence_status = "AXIAL_STEREO_EXTERNAL_REPRESENTATION_REQUIRED", "EVIDENCE_CONFIRMED"
            reasons.append("AXIAL_STEREO_EXTERNAL_REPRESENTATION_REQUIRED")
        elif binding_status == "STEREO_LABEL_BINDING_AMBIGUOUS":
            stereo_status, evidence_status = "STEREO_LABEL_BINDING_AMBIGUOUS", "EVIDENCE_INSUFFICIENT"
            reasons.append("STEREO_LABEL_BINDING_AMBIGUOUS")
        elif assignment_mapping_status == "LOCANT_ATOM_MAP_REQUIRED":
            stereo_status, evidence_status = "STEREO_LOCANT_MAPPING_REQUIRED", "EVIDENCE_INSUFFICIENT"
            reasons.append("STEREO_LOCANT_ATOM_MAP_REQUIRED")
        elif document_descriptor and rdkit_descriptor is None:
            stereo_status, evidence_status = "STEREO_MISSING_IN_SMILES", "EVIDENCE_CONFLICT"
            reasons.append("STEREO_MISSING_IN_SMILES")
        elif descriptor_match is False:
            stereo_status, evidence_status = "STEREO_DESCRIPTOR_CONFLICT", "EVIDENCE_CONFLICT"
            reasons.append("STEREO_DESCRIPTOR_CONFLICT")
        elif assignment_mapping_status == "EXPLICIT_LOCANT_ATOM_MAP_MATCH":
            stereo_status, evidence_status = (
                "STEREO_XRAY_CONFIRMED"
                if any(
                    item["evidence_type"] == "XRAY_CONFIRMED"
                    and item["binding"] == "STEREO_LABEL_BOUND"
                    for item in all_text
                )
                else "STEREO_TEXT_CONFIRMED"
            ), "EVIDENCE_CONFIRMED"
            release_stereo = True
        elif document_descriptor and descriptor_match is True:
            stereo_status, evidence_status = ("STEREO_XRAY_CONFIRMED" if any(item["evidence_type"] == "XRAY_CONFIRMED" and item["binding"] == "STEREO_LABEL_BOUND" for item in all_text) else "STEREO_TEXT_CONFIRMED"), "EVIDENCE_CONFIRMED"
            release_stereo = True
        elif has_confirmed_image_geometry and has_rdkit_stereo_risk:
            stereo_status, evidence_status = "STEREO_IMAGE_CONFIRMED", "EVIDENCE_CONFIRMED"
            release_stereo = True
        elif any(item["evidence_type"] == "OPTICAL_ROTATION_ONLY" for item in all_text):
            stereo_status, evidence_status = "OPTICAL_ROTATION_INSUFFICIENT", "EVIDENCE_INSUFFICIENT"
            reasons.append("OPTICAL_ROTATION_INSUFFICIENT")
        elif any(item["evidence_type"] == "EE_ONLY" for item in all_text):
            stereo_status, evidence_status = "EE_ONLY_INSUFFICIENT", "EVIDENCE_INSUFFICIENT"
            reasons.append("EE_ONLY_INSUFFICIENT")
        elif image_unresolved:
            # The visual stage tells us it could not verify a wedge/hash; it
            # is not itself a positive document descriptor. Preserve that
            # failure reason while retaining the canonical terminal state for
            # an otherwise evidence-free structure.
            stereo_status, evidence_status = "STEREO_UNRESOLVED", "NO_EVIDENCE"
            reasons.append("IMAGE_STEREO_UNRESOLVED")
        else:
            stereo_status, evidence_status = "STEREO_UNRESOLVED", "NO_EVIDENCE"
            reasons.append("NO_EXPLICIT_STEREO_EVIDENCE")
        evidence_types = {
            str(item.get("evidence_type"))
            for item in bound_evidence
            if isinstance(item, dict)
        }
        if stereo_status == "STEREO_NOT_APPLICABLE":
            evidence_classification = "NOT_APPLICABLE"
        elif upstream_stereo_conflict or descriptor_match is False:
            evidence_classification = "STEREO_CONFLICT"
        elif audit.get("status") != "SUCCESS" or (assigned_count > 0 and not has_document_stereo_claim and not has_confirmed_image_geometry):
            evidence_classification = "INVALID_STEREO_TAG"
        elif unassigned_count > 0 or (document_descriptor and rdkit_descriptor is None):
            evidence_classification = "STEREOGENIC_UNASSIGNED"
        elif "XRAY_CONFIRMED" in evidence_types and descriptor_match is True:
            evidence_classification = "X_RAY_CONFIRMED"
        elif (
            descriptor_match is True
            and (document_descriptor or document_assignments)
            and evidence_types & {
            "EXPLICIT_TEXT_R", "EXPLICIT_TEXT_S", "EXPLICIT_TEXT_E",
            "EXPLICIT_TEXT_Z", "EXPLICIT_TEXT_RA", "EXPLICIT_TEXT_SA",
            "SI_SYSTEMATIC_NAME",
            }
        ):
            evidence_classification = "TEXT_DIRECT_CONFIRMED"
        elif evidence_types & {"KNOWN_COMPOUND_COMPARISON", "INFERRED_FROM_REACTION"}:
            evidence_classification = "ANALOGY_SUPPORTED"
        elif has_confirmed_image_geometry or "DR_ONLY" in evidence_types:
            evidence_classification = "RELATIVE_STEREO_ONLY"
        else:
            evidence_classification = "STEREOGENIC_UNASSIGNED"
        render_path = _decode_render(audit, renders_dir / f"{_safe_name(structure_id)}.png") if audit.get("status") == "SUCCESS" else None
        review_needed = (image_unresolved and has_rdkit_stereo_risk) or stereo_status in {"STEREO_DESCRIPTOR_CONFLICT", "STEREO_LOCANT_MAPPING_REQUIRED", "STEREO_LABEL_BINDING_AMBIGUOUS", "IMAGE_STEREO_UNRESOLVED", "AXIAL_STEREO_EXTERNAL_REPRESENTATION_REQUIRED", "COORDINATION_STEREO_UNRESOLVED", "HUMAN_REVIEW_REQUIRED"}
        package_path = self._write_review_package(bundles_dir, structure_id, label, validated, visual, all_text, audit, render_path) if review_needed else None
        review_status = "REVIEW_PACKAGE_CREATED" if package_path else "NOT_REQUESTED"
        release_connectivity = validated.get("release_connectivity") is True
        release_to_graph = release_connectivity and (release_stereo or not self.settings.require_complete_stereo_for_graph)
        # The formal CSV never receives an isomeric SMILES whose stereo has
        # not been independently confirmed, even when a graph policy permits
        # a connectivity-only research node.
        release_to_csv = release_connectivity and release_stereo
        if not release_stereo and self.settings.require_complete_stereo_for_graph:
            reasons.append("COMPLETE_STEREO_REQUIRED_FOR_GRAPH")
        confidence = 0.98 if release_stereo else 0.0 if evidence_status == "NO_EVIDENCE" else 0.5
        record = {
            "structure_id": structure_id, "segment_id": segment_id, "compound_label": label, "stereo_type": stereo_type if stereo_type in {"TETRAHEDRAL", "DOUBLE_BOND", "AXIAL", "COORDINATION", "NONE", "UNKNOWN"} else "UNKNOWN",
            "text_evidence": [item for item in all_text if item["source_type"] != "SUPPORTING_INFORMATION"], "image_evidence": image_evidence, "si_evidence": si_evidence, "xray_evidence": xray_evidence,
            "document_descriptor": document_descriptor, "rdkit_descriptor": rdkit_descriptor, "rdkit_descriptors": sorted(set(rdkit_descriptors)), "descriptor_match": descriptor_match,
            "potential_stereocenter_count": potential_count, "assigned_stereocenter_count": assigned_count, "unassigned_stereocenter_count": unassigned_count,
            "rdkit_stereo_audit": {key: value for key, value in audit.items() if key != "png_base64"}, "binding_status": binding_status, "evidence_status": evidence_status,
            "document_stereo_assignments": document_assignments,
            "rdkit_stereo_assignments": rdkit_stereo_assignments,
            "assignment_mapping_status": assignment_mapping_status,
            "stereo_status": stereo_status, "evidence_classification": evidence_classification, "confidence": confidence, "evidence_refs": evidence_refs, "review_package_path": package_path, "review_status": review_status,
            "rdkit_atom_index_render_path": render_path,
            "release_connectivity": release_connectivity, "release_stereo": release_stereo, "release_to_graph": release_to_graph, "release_to_csv": release_to_csv, "reasons": _unique(reasons),
        }
        provenance = [{"evidence_id": f"stereo-evidence:{structure_id}", "producer": self.stage_id, "source_type": "RDKit_STEREO_AUDIT", "source_ref": smiles or "missing-smiles", "source_hash": None, "page": None, "bbox": None, "field_paths": [f"records[{structure_id}].rdkit_stereo_audit"], "notes": "Audit-only RDKit CIP/EZ assignment; it did not alter the selected SMILES."}]
        return record, provenance, issues

    @staticmethod
    def _write_review_package(directory: Path, structure_id: str, label: str | None, validated: dict[str, Any], visual: dict[str, Any] | None, text_evidence: list[dict[str, Any]], audit: dict[str, Any], render_path: str | None) -> str:
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{_safe_name(structure_id)}.json"
        # No model origin, raw candidate, or release decision is included. The
        # package is evidence-only and a future Codex reviewer can only return
        # a constrained observation, not a new structure.
        package = {
            "protocol": "chem_workflow.stereo_evidence_review", "protocol_version": "1.0.0", "structure_id": structure_id, "compound_label": label,
            "images": {"original_figure": (visual or {}).get("original_crop_path"), "structure_crop": (visual or {}).get("structure_crop_path"), "context_crop": (visual or {}).get("context_crop_path"), "rdkit_stereo_render": render_path},
            "text_evidence_candidates": text_evidence, "rdkit_cip_summary": {key: value for key, value in audit.items() if key not in {"png_base64", "canonical_smiles"}},
            "visual_review_summary": {key: (visual or {}).get(key) for key in ("visual_stereo_status", "visual_outcome", "review_status", "evidence_refs")},
            "instructions": ["Assess only the cited stereochemical evidence.", "Do not generate, modify, select, or return SMILES.", "Do not return release decisions."],
        }
        atomic_write_json(path, package)
        return str(path.resolve())
