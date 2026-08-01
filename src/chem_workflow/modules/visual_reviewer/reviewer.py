"""Final visual gate for validated, graph-eligible chemical structures.

The stage is intentionally append-only.  It writes a review artifact and a
queue, but never mutates ``resolved_structures.json`` or
``validated_structures.json``.  A downstream Reaction Graph builder must read
this artifact's deterministic ``release_to_graph`` value.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
import re
from typing import Any

from PIL import Image, UnidentifiedImageError

from chem_workflow.interfaces.base_module import BaseModule, ModuleExecution
from chem_workflow.io import atomic_write_json, load_json, sha256_file, sha256_value
from chem_workflow.modules.visual_reviewer.adapters import (
    DisabledVisualReviewer,
    JsonCommandRdkitStructureRenderer,
    StructureRenderer,
    VisualReviewer,
    VisualReviewerResult,
)
from chem_workflow.modules.visual_reviewer.programmatic import audit_depiction, audit_model_source_graph
from chem_workflow.modules.visual_reviewer.topology_validator import (
    CONNECTIVITY_REVIEW_STATUS,
    DEPICTION_EQUIVALENCE_STATUS,
    STEREO_REVIEW_STATUS,
    TOPOLOGY_REVIEW_CONTRACT,
    is_orientation_only_reason,
    topology_reference,
    validate_topology_review,
)
from chem_workflow.schemas.common import make_artifact, validate_artifact
from chem_workflow.schemas.visual_structure_review import (
    DEPICTION_EQUIVALENCE_SCHEMA,
    DEPICTION_EQUIVALENCE_SCHEMA_NAME,
    REVIEW_STATUS,
    SCHEMA_NAME,
    VISUAL_REVIEW_VALIDATION_SCHEMA,
    VISUAL_REVIEW_VALIDATION_SCHEMA_NAME,
    VISUAL_STRUCTURE_REVIEW_SCHEMA,
)
from chem_workflow.statuses.common import ModuleStatus


VISUAL_REVIEWER_VERSION = "visual-structure-reviewer-2.3.0"
PROMPT_VERSION = TOPOLOGY_REVIEW_CONTRACT
_MATCH_FIELDS = (
    "scaffold_match",
    "atom_elements_match",
    "substituent_identity_match",
    "substituent_position_match",
    "bond_order_match",
    "aromaticity_match",
    "charge_match",
    "component_count_match",
    "abbreviation_match",
    "stereo_match",
)
_NON_STEREO_MATCH_FIELDS = tuple(field for field in _MATCH_FIELDS if field != "stereo_match")
_RESOLVED_SYMBOL_STATUSES = {"RESOLVED", "RESOLVED_FROM_TEXT"}
_SEMANTIC_EVIDENCE_PRIORITY = {
    "SI_SYNTHESIS_RECORD": 0,
    "COMPOUND_NAME": 1,
    "TABLE_ROW": 2,
    "REACTION_RELATION": 3,
    "FIGURE_CAPTION": 4,
    "TEXT_BLOCK": 5,
}
_MAX_SEMANTIC_EVIDENCE_ROWS = 8
_MAX_SEMANTIC_EVIDENCE_CHARS_PER_ROW = 1_200


@dataclass(frozen=True)
class VisualStructureReviewSettings:
    validated_structures_path: Path
    resolved_structures_path: Path
    structure_segments_path: Path
    crop_qc_path: Path
    # Public, label-bound article/SI evidence.  It is supplied to the blind
    # reviewer as corroborating source evidence only; it never includes a
    # candidate identity or gives authority to write a molecular graph.
    paper_evidence_index_path: Path | None = None
    symbol_definitions_path: Path | None = None
    structure_ids: tuple[str, ...] = ()
    # This is an explicit non-release audit route.  It records deterministic
    # candidate checks when a blinded reviewer supplied no connectivity claim;
    # it never substitutes for source-image or stereo evidence.
    programmatic_connectivity_audit: bool = False
    ocsr_candidates_path: Path | None = None
    abbreviation_registry_config_path: Path | None = None
    ai_vision_abbreviation_registry_path: Path | None = None
    # Pixel/coordinate agreement is an efficiency signal only.  It is not
    # reliable for ring-size, aryl-regioisomer, carbonyl-chain or stereo
    # mistakes, so those structures always require the independent reviewer.
    require_independent_structural_audit_for_high_risk: bool = True


def _read_data(path: Path) -> dict[str, Any]:
    value = load_json(path)
    if not isinstance(value, dict):
        raise ValueError(f"Expected a JSON object: {path}")
    data = value.get("data", value)
    if not isinstance(data, dict):
        raise ValueError(f"Expected a public data object: {path}")
    return data


def _unique_strings(values: object) -> list[str]:
    if not isinstance(values, list):
        return []
    return list(dict.fromkeys(str(value) for value in values if isinstance(value, str) and value))


def _label_bound_semantic_evidence(index: dict[str, Any] | None, *, compound_label: object) -> list[dict[str, Any]]:
    """Return a bounded, source-only paper/SI context for one visible label.

    The indexer already links source text to labels.  Requiring that link is
    important: substring search would confuse e.g. ``3a`` with an unrelated
    table entry.  The reduced representation deliberately excludes all
    candidate/arbitration fields and is safe to place in the blind bundle.
    """

    if not isinstance(index, dict) or not isinstance(compound_label, str) or not compound_label.strip():
        return []
    label = compound_label.strip().casefold()
    rows: list[dict[str, Any]] = []
    for item in index.get("evidence_records", []):
        if not isinstance(item, dict):
            continue
        labels = item.get("compound_labels")
        if not isinstance(labels, list) or label not in {value.casefold() for value in labels if isinstance(value, str)}:
            continue
        text = item.get("text_span")
        evidence_id = item.get("evidence_id")
        evidence_type = item.get("evidence_type")
        document_role = item.get("document_role")
        if not isinstance(text, str) or not text.strip() or not isinstance(evidence_id, str) or not evidence_id:
            continue
        # Preserve the blind comparison: source prose and names are useful,
        # but an index block that explicitly embeds an identifier string is
        # not a permissible substitute for the source drawing.
        if re.search(r"\b(?:smiles|inchi)\b", text, flags=re.IGNORECASE):
            continue
        if not isinstance(evidence_type, str) or not isinstance(document_role, str):
            continue
        normalized_text = " ".join(text.split())[:_MAX_SEMANTIC_EVIDENCE_CHARS_PER_ROW]
        rows.append(
            {
                "evidence_id": evidence_id,
                "evidence_type": evidence_type,
                "document_role": document_role,
                "page": item.get("page") if isinstance(item.get("page"), int) else None,
                "bbox": item.get("bbox") if isinstance(item.get("bbox"), list) else None,
                "text": normalized_text,
                "text_sha256": str(item.get("content_hash") or sha256_value(normalized_text)),
                "compound_labels": sorted(value for value in labels if isinstance(value, str)),
                "reaction_labels": sorted(value for value in item.get("reaction_labels", []) if isinstance(value, str)),
                "confidence": item.get("confidence") if isinstance(item.get("confidence"), (int, float)) and not isinstance(item.get("confidence"), bool) else None,
            }
        )
    rows.sort(
        key=lambda row: (
            _SEMANTIC_EVIDENCE_PRIORITY.get(str(row["evidence_type"]), 99),
            str(row["document_role"]),
            int(row["page"]) if isinstance(row["page"], int) else 1_000_000,
            str(row["evidence_id"]),
        )
    )
    return rows[:_MAX_SEMANTIC_EVIDENCE_ROWS]


def _visible_abbreviation_reference(value: object) -> dict[str, Any] | None:
    """Redact proposal-only SMILES while retaining a visual equivalence aid."""

    if not isinstance(value, dict):
        return None
    registry_id = value.get("registry_id")
    registry_version = value.get("registry_version")
    rows = value.get("allowed_abbreviations")
    if not isinstance(registry_id, str) or not registry_id or not isinstance(registry_version, str) or not registry_version or not isinstance(rows, list):
        raise ValueError("AI vision abbreviation registry is invalid for visual review.")
    references: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("AI vision abbreviation registry contains a non-object entry.")
        canonical = row.get("canonical_abbreviation")
        variants = row.get("display_variants")
        kind = row.get("kind")
        description = row.get("visual_expansion_description")
        if (
            not isinstance(canonical, str)
            or not canonical
            or not isinstance(variants, list)
            or not variants
            or any(not isinstance(item, str) or not item for item in variants)
            or kind not in {"ATTACHED_FRAGMENT", "DISCRETE_COUNTERION"}
            or not isinstance(description, str)
            or not description
        ):
            raise ValueError("AI vision abbreviation registry entry is invalid for visual review.")
        references.append(
            {
                "canonical_abbreviation": canonical,
                "display_variants": list(variants),
                "kind": kind,
                "visual_expansion_description": description,
            }
        )
    return {"registry_id": registry_id, "registry_version": registry_version, "allowed_display_abbreviations": references}


def _safe_name(value: str) -> str:
    return "".join(char if char.isalnum() or char in {"-", "_"} else "_" for char in value)


def _asset_path(value: object, source_json: Path) -> Path | None:
    if not isinstance(value, str) or not value.strip():
        return None
    candidate = Path(value)
    if not candidate.is_absolute():
        candidate = source_json.parent / candidate
    return candidate.resolve()


def _inspect_image(path: Path | None) -> tuple[str | None, str | None, str | None]:
    """Return absolute path, hash, and an explicit failure code if any."""
    if path is None:
        return None, None, "ASSET_PATH_MISSING"
    if not path.is_file():
        return str(path), None, "ASSET_NOT_FOUND"
    try:
        with Image.open(path) as image:
            image.verify()
    except (UnidentifiedImageError, OSError, ValueError):
        return str(path), None, "ASSET_IMAGE_INVALID"
    return str(path), sha256_file(path), None


def _neutral_symbol_definition(item: dict[str, Any]) -> dict[str, Any]:
    """Expose definition evidence without exposing a SMILES or arbitration data."""
    provenance = item.get("provenance") if isinstance(item.get("provenance"), list) else []
    return {
        "symbol": item.get("symbol") if isinstance(item.get("symbol"), str) else item.get("normalized_symbol"),
        "role": str(item.get("role") or "UNKNOWN_SYMBOL"),
        "status": str(item.get("status") or "UNRESOLVED"),
        "resolved_value": item.get("resolved_value") if isinstance(item.get("resolved_value"), str) else None,
        "is_molecular_atom": item.get("is_molecular_atom") if isinstance(item.get("is_molecular_atom"), bool) else None,
        "allow_dummy_atom_in_smiles": item.get("allow_dummy_atom_in_smiles") if isinstance(item.get("allow_dummy_atom_in_smiles"), bool) else None,
        "provenance": [
            {
                "source_type": entry.get("source_type"),
                "page": entry.get("page"),
                "bbox": entry.get("bbox"),
                "evidence_text": entry.get("evidence_text"),
            }
            for entry in provenance
            if isinstance(entry, dict)
        ],
    }


def _symbols_require_human_review(definitions: list[dict[str, Any]]) -> bool:
    for item in definitions:
        status = str(item.get("status") or "UNRESOLVED")
        role = str(item.get("role") or "UNKNOWN_SYMBOL")
        if status not in _RESOLVED_SYMBOL_STATUSES or role == "UNKNOWN_SYMBOL":
            return True
        if role == "DUMMY_ATOM":
            return True
    return False


def _dimension_status(value: object) -> str:
    if value is True:
        return "PASS"
    if value is False:
        return "MISMATCH"
    return "UNRESOLVED"


def _aromaticity_status(value: object) -> str:
    if value is True:
        return "PASS"
    if value is False:
        return "MISMATCH"
    return "AROMATICITY_UNRESOLVED"


def _secondary_model_status(resolved: dict[str, Any] | None) -> str:
    source = resolved.get("secondary_model_status") if isinstance(resolved, dict) else None
    return {
        "SECONDARY_MODEL_AVAILABLE": "AVAILABLE",
        "SECONDARY_MODEL_UNAVAILABLE": "UNAVAILABLE",
        "SECONDARY_MODEL_DISABLED_BY_POLICY": "DISABLED_BY_POLICY",
    }.get(source, "NOT_REQUESTED")


def _require_secondary_if_primary(base: dict[str, Any], reason: str) -> None:
    if base.get("_selection_source") != "MOLSCRIBE_PRIMARY":
        return
    base["secondary_escalation_required"] = True
    base["secondary_model_requirement"] = "REQUIRED"
    base["secondary_escalation_reasons"] = list(dict.fromkeys([*base.get("secondary_escalation_reasons", []), reason]))
    base["ocsr_release_status"] = "SECONDARY_MODEL_REQUIRED"


def _valid_source_aromaticity_observations(items: list[object], *, allow_controlled_abbreviation_reference: bool = False) -> bool:
    for item in items:
        if not isinstance(item, dict):
            return False
        required = {"ring_id", "visible_double_bond_count", "double_bond_position_evidence", "aromaticity_observation", "evidence"}
        if not required <= set(item):
            return False
        if not isinstance(item["ring_id"], str) or not item["ring_id"]:
            return False
        count = item["visible_double_bond_count"]
        if count is not None and (not isinstance(count, int) or isinstance(count, bool) or count < 0):
            return False
        if not isinstance(item["double_bond_position_evidence"], list) or not all(isinstance(value, str) and value for value in item["double_bond_position_evidence"]):
            return False
        if item["aromaticity_observation"] not in {"AROMATIC", "NON_AROMATIC", "AROMATICITY_UNRESOLVED"}:
            return False
        if not isinstance(item["evidence"], list) or not all(isinstance(value, str) and value for value in item["evidence"]):
            return False
        evidence_kind = item.get("aromaticity_evidence_kind", "ALTERNATING_DOUBLE_BONDS" if count is not None else "NONE")
        if evidence_kind not in {"ALTERNATING_DOUBLE_BONDS", "AROMATIC_CIRCLE", "EXPLICIT_TEXT_DEFINITION", "CONTROLLED_ABBREVIATION_REFERENCE", "NONE"}:
            return False
        if evidence_kind == "CONTROLLED_ABBREVIATION_REFERENCE" and not allow_controlled_abbreviation_reference:
            return False
        if item["aromaticity_observation"] == "AROMATIC" and not (count == 3 or evidence_kind in {"AROMATIC_CIRCLE", "EXPLICIT_TEXT_DEFINITION", "CONTROLLED_ABBREVIATION_REFERENCE"}):
            return False
        if item["aromaticity_observation"] == "AROMATICITY_UNRESOLVED" and (count is not None or evidence_kind != "NONE"):
            return False
    return True


def _semantic_assessment_issues(value: object, semantic_evidence: object, *, connectivity_status: object) -> list[str]:
    """Require a reviewer to account for every labelled paper/SI record.

    This deliberately validates *audit coverage*, not chemistry.  The model
    may say that a text record is not structure-determinative or visually
    insufficient, but cannot silently ignore a label-bound SI name that would
    expose an off-by-one ring/chain or regioisomer error.
    """

    evidence_rows = semantic_evidence if isinstance(semantic_evidence, list) else []
    expected = {
        str(row["evidence_id"])
        for row in evidence_rows
        if isinstance(row, dict) and isinstance(row.get("evidence_id"), str) and row["evidence_id"]
    }
    if not isinstance(value, list):
        return ["SEMANTIC_EVIDENCE_ASSESSMENTS_INVALID"]
    observed: set[str] = set()
    issues: list[str] = []
    contradiction = False
    allowed_statuses = {
        "CONSISTENT_WITH_RENDER",
        "CONTRADICTION_WITH_RENDER",
        "NOT_STRUCTURE_DETERMINATIVE",
        "EVIDENCE_INSUFFICIENT",
    }
    for index, item in enumerate(value):
        prefix = f"SEMANTIC_EVIDENCE_ASSESSMENT_{index}"
        required = {"evidence_id", "status", "source_text_observation", "comparison_rationale", "confidence"}
        if not isinstance(item, dict) or set(item) != required:
            issues.append(f"{prefix}_SCHEMA_INVALID")
            continue
        evidence_id = item.get("evidence_id")
        if not isinstance(evidence_id, str) or evidence_id not in expected:
            issues.append(f"{prefix}_EVIDENCE_ID_INVALID")
            continue
        if evidence_id in observed:
            issues.append(f"{prefix}_EVIDENCE_ID_DUPLICATE")
        observed.add(evidence_id)
        status = item.get("status")
        if status not in allowed_statuses:
            issues.append(f"{prefix}_STATUS_INVALID")
        elif status == "CONTRADICTION_WITH_RENDER":
            contradiction = True
        for key in ("source_text_observation", "comparison_rationale"):
            description = item.get(key)
            if not isinstance(description, str) or not description.strip():
                issues.append(f"{prefix}_{key.upper()}_INVALID")
        confidence = item.get("confidence")
        if not isinstance(confidence, (int, float)) or isinstance(confidence, bool) or not 0 <= confidence <= 1:
            issues.append(f"{prefix}_CONFIDENCE_INVALID")
    if observed != expected:
        issues.append("SEMANTIC_EVIDENCE_ASSESSMENT_COVERAGE_REQUIRED")
    if contradiction and connectivity_status == "CONNECTIVITY_VISUAL_PASS":
        issues.append("SEMANTIC_CONTRADICTION_CANNOT_CONNECTIVITY_PASS")
    return issues


def _has_aromaticity_mismatch_evidence(items: list[dict[str, Any]]) -> bool:
    """A mismatch must cite an actual visible count and locations, never shape."""
    for item in items:
        if item.get("visible_double_bond_count") is not None and item.get("double_bond_position_evidence"):
            return True
    return False


def _valid_source_anchor_observations(items: object, known_anchor_ids: set[str]) -> bool:
    """Validate source-image anchor observations without using screen direction.

    Bounding boxes locate evidence for a human reviewer; they never determine
    molecular identity.  The relationship description must state a local graph
    relation, not merely say that a feature moved left/right/up/down.
    """

    if not isinstance(items, list) or not items:
        return False
    for item in items:
        if not isinstance(item, dict) or item.get("anchor_id") not in known_anchor_ids:
            return False
        region = item.get("source_region")
        if not isinstance(region, list) or len(region) != 4 or not all(isinstance(value, (int, float)) and not isinstance(value, bool) for value in region):
            return False
        description = item.get("observed_feature")
        if not isinstance(description, str) or not description.strip() or is_orientation_only_reason(description):
            return False
        confidence = item.get("confidence")
        if not isinstance(confidence, (int, float)) or isinstance(confidence, bool) or not 0 <= confidence <= 1:
            return False
    return True


def _derived_visual_outcome(connectivity: str, stereo: str) -> str:
    if connectivity == "CONNECTIVITY_VISUAL_PASS":
        if stereo in {"STEREO_UNRESOLVED", "STEREO_EVIDENCE_INSUFFICIENT", "MIRROR_DEPICTION_STEREO_RISK"}:
            return "VISUAL_STEREO_UNRESOLVED"
        return "VISUAL_EXACT_MATCH"
    if connectivity == "CONNECTIVITY_EVIDENCE_INSUFFICIENT":
        return "VISUAL_EVIDENCE_INSUFFICIENT"
    if connectivity in CONNECTIVITY_REVIEW_STATUS:
        return "VISUAL_MISMATCH"
    return "HUMAN_REVIEW_REQUIRED"


def _compatibility_match_fields(connectivity: str, stereo: str, mismatch_categories: list[str]) -> dict[str, bool | None]:
    """Project topology observations to legacy audit dimensions.

    These values are program-derived for downstream compatibility.  The visual
    reviewer supplies only topology and stereo observations, never a second set
    of release-adjacent booleans.
    """

    values: dict[str, bool | None] = {field: True for field in _NON_STEREO_MATCH_FIELDS}
    if connectivity == "CONNECTIVITY_EVIDENCE_INSUFFICIENT":
        values = {field: None for field in _NON_STEREO_MATCH_FIELDS}
    elif connectivity != "CONNECTIVITY_VISUAL_PASS":
        if "SUBSTITUENT_ATTACHMENT_MISMATCH" in mismatch_categories:
            values["substituent_position_match"] = False
        elif "BOND_ORDER_MISMATCH" in mismatch_categories:
            values["bond_order_match"] = False
        elif "RING_TOPOLOGY_MISMATCH" in mismatch_categories:
            values["scaffold_match"] = False
        elif "ATOM_OR_CHARGE_MISMATCH" in mismatch_categories:
            values["atom_elements_match"] = False
            values["charge_match"] = False
        else:
            values["scaffold_match"] = False
    values["stereo_match"] = (
        True if stereo == "STEREO_VISUAL_PASS" else False if stereo in {"STEREO_MISMATCH", "MIRROR_DEPICTION_STEREO_RISK"} else None
    )
    return values


class VisualStructureReviewer(BaseModule):
    """Render selected canonical structures and enforce a blinded visual gate."""

    stage_id = "visual_structure_reviewer"
    producer_module = "visual_structure_reviewer"
    producer_version = VISUAL_REVIEWER_VERSION
    schema_name = SCHEMA_NAME
    output_schema = VISUAL_STRUCTURE_REVIEW_SCHEMA

    def __init__(
        self,
        settings: VisualStructureReviewSettings,
        *,
        renderer: StructureRenderer,
        reviewer: VisualReviewer | None = None,
    ) -> None:
        self.settings = settings
        self.renderer = renderer
        self.reviewer = reviewer or DisabledVisualReviewer()

    def empty_data(self) -> dict[str, Any]:
        return {
            "document_id": "unavailable",
            "source_validated_structures_path": "unavailable",
            "source_resolved_structures_path": "unavailable",
            "source_structure_segments_path": "unavailable",
            "source_crop_qc_path": "unavailable",
            "source_paper_evidence_index_path": None,
            "source_symbol_definitions_path": None,
            "reviewer_version": VISUAL_REVIEWER_VERSION,
            "renderer_backend": self.renderer.provenance_config(),
            "reviewer_backend": self.reviewer.provenance_config(),
            "outputs": {
                "visual_structure_review": "unavailable",
                "visual_review_queue": "unavailable",
                "visual_review_validation": "unavailable",
                "depiction_equivalence_report": "unavailable",
                "review_bundles_dir": "unavailable",
                "rendered_structures_dir": "unavailable",
            },
            "reviews": [],
            "review_queue": [],
            "status_summary": {"NO_ELIGIBLE_STRUCTURES": 1},
            "document_status": "NO_ELIGIBLE_STRUCTURES",
        }

    def execute(self, context, inputs: dict[str, dict[str, Any]]) -> ModuleExecution:
        del inputs
        paths = {
            "validated": self.settings.validated_structures_path.resolve(),
            "resolved": self.settings.resolved_structures_path.resolve(),
            "segments": self.settings.structure_segments_path.resolve(),
            "crop_qc": self.settings.crop_qc_path.resolve(),
        }
        if self.settings.paper_evidence_index_path is not None:
            paths["paper_evidence"] = self.settings.paper_evidence_index_path.resolve()
        if self.settings.symbol_definitions_path is not None:
            paths["symbols"] = self.settings.symbol_definitions_path.resolve()
        if self.settings.ocsr_candidates_path is not None:
            paths["ocsr"] = self.settings.ocsr_candidates_path.resolve()
        if self.settings.abbreviation_registry_config_path is not None:
            paths["abbreviation_registry_config"] = self.settings.abbreviation_registry_config_path.resolve()
        if self.settings.ai_vision_abbreviation_registry_path is not None:
            paths["ai_vision_abbreviation_registry"] = self.settings.ai_vision_abbreviation_registry_path.resolve()
        for name, path in paths.items():
            if not path.is_file():
                raise FileNotFoundError(f"{name} public JSON does not exist: {path}")
        source = {name: _read_data(path) for name, path in paths.items()}
        visible_abbreviation_reference = _visible_abbreviation_reference(source.get("ai_vision_abbreviation_registry"))
        document_ids = {
            str(data["document_id"])
            for data in source.values()
            if isinstance(data.get("document_id"), str) and data["document_id"]
        }
        if len(document_ids) != 1:
            raise ValueError("Visual-review inputs must share exactly one document_id.")
        document_id = document_ids.pop()
        validated_rows = [
            item
            for item in source["validated"].get("validated_structures", source["validated"].get("structures", []))
            if isinstance(item, dict) and isinstance(item.get("structure_id"), str)
        ]
        if self.settings.structure_ids:
            requested = set(self.settings.structure_ids)
            validated_rows = [item for item in validated_rows if str(item["structure_id"]) in requested]
        resolved_by_id = {
            str(item["structure_id"]): item
            for item in source["resolved"].get("structures", [])
            if isinstance(item, dict) and isinstance(item.get("structure_id"), str)
        }
        segments_by_id = {
            str(item["segment_id"]): item
            for item in source["segments"].get("segments", [])
            if isinstance(item, dict) and isinstance(item.get("segment_id"), str)
        }
        figures_by_id = {
            str(item["figure_id"]): item
            for item in source["segments"].get("figures", [])
            if isinstance(item, dict) and isinstance(item.get("figure_id"), str)
        }
        crops_by_id = {
            str(item["segment_id"]): item
            for item in source["crop_qc"].get("crops", [])
            if isinstance(item, dict) and isinstance(item.get("segment_id"), str)
        }
        symbols_by_segment: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for item in source.get("symbols", {}).get("definitions", []):
            if isinstance(item, dict) and isinstance(item.get("segment_id"), str):
                symbols_by_segment[str(item["segment_id"])].append(item)
        candidates_by_id: dict[str, dict[str, Any]] = {}
        for target in source.get("ocsr", {}).get("targets", []):
            if isinstance(target, dict):
                for candidate in target.get("candidates", []):
                    if isinstance(candidate, dict) and isinstance(candidate.get("candidate_id"), str):
                        candidates_by_id[str(candidate["candidate_id"])] = candidate

        context.prepare()
        artifact_dir = context.artifact_dir / self.stage_id
        renders_dir = artifact_dir / "rendered_structures"
        bundles_dir = artifact_dir / "review_bundles"
        output_paths = {
            "visual_structure_review": artifact_dir / "visual_structure_review.json",
            "visual_review_queue": artifact_dir / "visual_review_queue.json",
            "visual_review_validation": artifact_dir / "visual_review_validation.json",
            "depiction_equivalence_report": artifact_dir / "depiction_equivalence_report.json",
            "review_bundles_dir": bundles_dir,
            "rendered_structures_dir": renders_dir,
        }
        reviews: list[dict[str, Any]] = []
        queue: list[dict[str, Any]] = []
        validations: list[dict[str, Any]] = []
        depictions: list[dict[str, Any]] = []
        provenance: list[dict[str, Any]] = []
        issues: list[dict[str, Any]] = []
        for validated in sorted(validated_rows, key=lambda item: str(item["structure_id"])):
            if not self._is_in_scope(validated, resolved_by_id.get(str(validated["structure_id"])), segments_by_id.get(str(validated.get("segment_id") or ""))):
                continue
            review, row_provenance, row_issues = self._review_one(
                validated=validated,
                resolved=resolved_by_id.get(str(validated["structure_id"])),
                selected_candidate=candidates_by_id.get(str((resolved_by_id.get(str(validated["structure_id"])) or {}).get("selected_candidate_id") or "")),
                segment=segments_by_id.get(str(validated.get("segment_id") or "")),
                crop_qc=crops_by_id.get(str(validated.get("segment_id") or "")),
                figure_by_id=figures_by_id,
                definitions=symbols_by_segment.get(str(validated.get("segment_id") or ""), []),
                visible_abbreviation_reference=visible_abbreviation_reference,
                semantic_evidence=_label_bound_semantic_evidence(
                    source.get("paper_evidence"), compound_label=validated.get("compound_label")
                ),
                source_paths=paths,
                renders_dir=renders_dir,
                bundles_dir=bundles_dir,
            )
            reviews.append(review)
            validations.append(
                {
                    "structure_id": review["structure_id"],
                    "review_task_sha256": review["visual_review_task_sha256"],
                    "review_result_sha256": review["visual_review_result_sha256"],
                    "validation_status": review["visual_review_validation_status"],
                    "validation_issues": review["visual_review_validation_issues"],
                    "orientation_retry_count": review["orientation_retry_count"],
                    "orientation_retry_status": review["orientation_retry_status"],
                }
            )
            depictions.append(
                {
                    "structure_id": review["structure_id"],
                    "connectivity_review_status": review["connectivity_review_status"],
                    "stereo_review_status": review["stereo_review_status"],
                    "depiction_equivalence_status": review["depiction_equivalence_status"],
                    "subgraph_equivalence": review["subgraph_equivalence"],
                    "mismatch_categories": review["mismatch_categories"],
                    "anchor_comparisons": review["anchor_comparisons"],
                    "mismatch_evidence": review["mismatch_evidence"],
                }
            )
            provenance.extend(row_provenance)
            issues.extend(row_issues)
            if not review["release_to_graph"]:
                queue.append(
                    {
                        "structure_id": review["structure_id"],
                        "segment_id": review["segment_id"],
                        "review_status": review["review_status"],
                        "next_action": review["next_action"],
                        "reasons": review["unexplained_differences"] or [review["review_status"]],
                        "evidence_refs": review["evidence_refs"],
                    }
                )
        # Local control facts never cross the public artifact boundary.
        for review in reviews:
            review.pop("_selection_source", None)
            review.pop("_raw_smiles", None)
        summary = Counter(review["review_status"] for review in reviews)
        summary["RELEASE_TO_GRAPH"] = sum(item["release_to_graph"] for item in reviews)
        if not reviews:
            document_status, module_status = "NO_ELIGIBLE_STRUCTURES", ModuleStatus.NO_DATA
        elif any(item["review_status"] == "RDKIT_RENDER_FAILED" for item in reviews):
            document_status, module_status = "RDKIT_RENDER_UNAVAILABLE", ModuleStatus.REVIEW_REQUIRED
        elif queue:
            document_status, module_status = "REVIEW_REQUIRED", ModuleStatus.REVIEW_REQUIRED
        else:
            document_status, module_status = "VISUAL_REVIEW_COMPLETE", ModuleStatus.SUCCESS
        bare = {"document_id": document_id, "reviewer_version": VISUAL_REVIEWER_VERSION}
        atomic_write_json(output_paths["visual_review_queue"], {**bare, "queue": queue})
        queue_sha256 = sha256_file(output_paths["visual_review_queue"])
        for review in reviews:
            review["visual_review_queue_sha256"] = queue_sha256
        for validation_row in validations:
            validation_row["visual_review_queue_sha256"] = queue_sha256
        atomic_write_json(output_paths["visual_structure_review"], {**bare, "reviews": reviews, "status_summary": dict(sorted(summary.items()))})
        sidecar_inputs = {name: sha256_file(path) for name, path in sorted(paths.items())}
        sidecar_common = {
            "run_id": context.run_id,
            "stage_id": self.stage_id,
            "status": module_status,
            "producer_module": self.stage_id,
            "producer_version": VISUAL_REVIEWER_VERSION,
            "provenance": provenance,
            "issues": issues,
            "metrics": {
                "candidate_count": len(reviews),
                "release_to_graph_count": sum(item["release_to_graph"] for item in reviews),
                "review_queue_count": len(queue),
            },
            "input_fingerprints": sidecar_inputs,
            "config_fingerprints": {"config_sha256": sha256_value(context.config)},
            "model_weight_sha256": self._model_weight_sha256(),
        }
        validation_artifact = make_artifact(
            schema_name=VISUAL_REVIEW_VALIDATION_SCHEMA_NAME,
            data={**bare, "validations": validations},
            **sidecar_common,
        )
        depiction_artifact = make_artifact(
            schema_name=DEPICTION_EQUIVALENCE_SCHEMA_NAME,
            data={**bare, "depictions": depictions},
            **sidecar_common,
        )
        validate_artifact(validation_artifact, VISUAL_REVIEW_VALIDATION_SCHEMA)
        validate_artifact(depiction_artifact, DEPICTION_EQUIVALENCE_SCHEMA)
        atomic_write_json(output_paths["visual_review_validation"], validation_artifact)
        atomic_write_json(output_paths["depiction_equivalence_report"], depiction_artifact)
        data = {
            "document_id": document_id,
            "source_validated_structures_path": str(paths["validated"]),
            "source_resolved_structures_path": str(paths["resolved"]),
            "source_structure_segments_path": str(paths["segments"]),
            "source_crop_qc_path": str(paths["crop_qc"]),
            "source_paper_evidence_index_path": str(paths["paper_evidence"]) if "paper_evidence" in paths else None,
            "source_symbol_definitions_path": str(paths["symbols"]) if "symbols" in paths else None,
            "reviewer_version": VISUAL_REVIEWER_VERSION,
            "renderer_backend": self.renderer.provenance_config(),
            "reviewer_backend": self.reviewer.provenance_config(),
            "outputs": {key: str(path.resolve()) for key, path in output_paths.items()},
            "reviews": reviews,
            "review_queue": queue,
            "status_summary": dict(sorted(summary.items())),
            "document_status": document_status,
        }
        return ModuleExecution(
            status=module_status,
            data=data,
            provenance=provenance,
            issues=issues,
            metrics={"candidate_count": len(reviews), "release_to_graph_count": sum(item["release_to_graph"] for item in reviews), "review_queue_count": len(queue)},
        )

    @staticmethod
    def _is_in_scope(validated: dict[str, Any], resolved: dict[str, Any] | None, segment: dict[str, Any] | None) -> bool:
        del resolved, segment
        if validated.get("release_to_graph") is not True or validated.get("release_connectivity") is not True:
            return False
        if not isinstance(validated.get("canonical_smiles_isomeric"), str):
            return False
        # The known roles make the intended scope explicit.  A released
        # ``unknown`` is also reviewed rather than silently omitted: it may be
        # a ligand/catalyst whose role has not yet been represented by the
        # upstream public schema.  Extra review is safe; omitted evidence is
        # not.  Reagents without a structure segment subsequently receive the
        # explicit REVIEW_BUNDLE_INVALID status and cannot enter the graph.
        return True

    def _review_one(
        self,
        *,
        validated: dict[str, Any],
        resolved: dict[str, Any] | None,
        selected_candidate: dict[str, Any] | None,
        segment: dict[str, Any] | None,
        crop_qc: dict[str, Any] | None,
        figure_by_id: dict[str, dict[str, Any]],
        definitions: list[dict[str, Any]],
        visible_abbreviation_reference: dict[str, Any] | None,
        semantic_evidence: list[dict[str, Any]],
        source_paths: dict[str, Path],
        renders_dir: Path,
        bundles_dir: Path,
    ) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
        structure_id = str(validated["structure_id"])
        segment_id = str(validated.get("segment_id") or structure_id)
        role = self._role(validated, resolved, segment)
        figure_id = segment.get("figure_id") if isinstance(segment, dict) and isinstance(segment.get("figure_id"), str) else None
        figure = figure_by_id.get(figure_id or "")
        figure_path = _asset_path(figure.get("image_path") if isinstance(figure, dict) else None, source_paths["segments"])
        structure_path = _asset_path(
            crop_qc.get("selected_crop_path") if isinstance(crop_qc, dict) else (segment.get("structure_crop_path") if isinstance(segment, dict) else None),
            source_paths["crop_qc"] if isinstance(crop_qc, dict) else source_paths["segments"],
        )
        context_path = _asset_path(segment.get("context_crop_path") if isinstance(segment, dict) else None, source_paths["segments"])
        original_crop_path, figure_hash, figure_error = _inspect_image(figure_path)
        structure_crop_path, structure_hash, structure_error = _inspect_image(structure_path)
        context_crop_path, context_hash, context_error = _inspect_image(context_path)
        evidence_refs = _unique_strings(validated.get("evidence_refs")) or [f"visual-review:{structure_id}"]
        provenance: list[dict[str, Any]] = []
        for item in semantic_evidence:
            provenance.append(
                {
                    "evidence_id": f"visual-semantic:{item['evidence_id']}",
                    "producer": self.stage_id,
                    "source_type": "LABEL_BOUND_PAPER_SEMANTIC_EVIDENCE",
                    "source_ref": str(item["evidence_id"]),
                    "source_hash": str(item["text_sha256"]),
                    "page": item.get("page"),
                    "bbox": item.get("bbox"),
                    "field_paths": ["reviews"],
                    "notes": "Label-bound paper/SI text supplied as corroborating source evidence; it has no candidate or release authority.",
                }
            )
        for kind, path, digest, error in (
            ("ORIGINAL_FIGURE", original_crop_path, figure_hash, figure_error),
            ("STRUCTURE_CROP", structure_crop_path, structure_hash, structure_error),
            ("CONTEXT_CROP", context_crop_path, context_hash, context_error),
        ):
            if path and digest:
                provenance.append(
                    {
                        "evidence_id": f"visual-{kind.lower()}-{sha256_value([structure_id, digest])[:16]}",
                        "producer": self.stage_id,
                        "source_type": kind,
                        "source_ref": path,
                        "source_hash": digest,
                        "page": segment.get("page_number") if isinstance(segment, dict) and isinstance(segment.get("page_number"), int) else None,
                        "bbox": segment.get("bbox_figure") if isinstance(segment, dict) and isinstance(segment.get("bbox_figure"), list) else None,
                        "field_paths": ["reviews"],
                        "notes": None,
                    }
                )
        asset_errors = [error for error in (figure_error, structure_error, context_error) if error]
        base = self._base_record(
            structure_id=structure_id,
            segment_id=segment_id,
            figure_id=figure_id,
            label=validated.get("compound_label"),
            role=role,
            original_crop_path=original_crop_path,
            structure_crop_path=structure_crop_path,
            context_crop_path=context_crop_path,
            validated=validated,
            resolved=resolved,
            evidence_refs=evidence_refs,
        )
        base["source_crop_sha256"] = structure_hash
        if asset_errors:
            base.update(
                {
                    "review_status": "REVIEW_BUNDLE_INVALID",
                    "unexplained_differences": asset_errors,
                    "next_action": "HUMAN_REVIEW_REQUIRED",
                }
            )
            return base, provenance, [self._issue("REVIEW_BUNDLE_INVALID", "Required visual evidence asset is unavailable or undecodable.", structure_id, errors=asset_errors)]
        render = self.renderer.render(str(validated["canonical_smiles_isomeric"]))
        if render.status != "SUCCESS" or render.png_bytes is None:
            base.update(
                {
                    "review_status": "RDKIT_RENDER_FAILED",
                    "unexplained_differences": [str(render.error_code or "RDKIT_RENDER_FAILED")],
                    "next_action": "HUMAN_REVIEW_REQUIRED",
                }
            )
            return base, provenance, [self._issue(str(render.error_code or "RDKIT_RENDER_FAILED"), str(render.error_message or "RDKit structure rendering failed."), structure_id)]
        rendered_path = (renders_dir / f"{_safe_name(structure_id)}.png").resolve()
        rendered_path.parent.mkdir(parents=True, exist_ok=True)
        rendered_path.write_bytes(render.png_bytes)
        rendered_path_string, rendered_hash, rendered_error = _inspect_image(rendered_path)
        if rendered_error:
            base.update(
                {
                    "review_status": "RDKIT_RENDER_FAILED",
                    "unexplained_differences": [rendered_error],
                    "next_action": "HUMAN_REVIEW_REQUIRED",
                }
            )
            return base, provenance, [self._issue(rendered_error, "RDKit renderer did not create a readable evidence image.", structure_id)]
        base["rendered_structure_path"] = rendered_path_string
        base["rdkit_render_sha256"] = rendered_hash
        base["rdkit_audit_summary"] = render.audit_summary
        # This is deliberately a *depiction* check, not a stereo release.  A
        # renderer can establish that the frozen selected graph contains a
        # stereo mark which the reviewer must compare to the source crop; it
        # cannot establish that the paper supports that graph.  The latter is
        # decided only by the later stereo-evidence gate.  Depending on the
        # validator's earlier ``release_stereo`` here created a cycle: visual
        # evidence could never reach that later gate when it was needed to
        # establish stereo in the first place.
        stereo_required = str(validated.get("stereo_status") or "") != "STEREO_NOT_APPLICABLE"
        if not stereo_required:
            base["rdkit_stereo_status"] = "RDKIT_STEREO_NOT_APPLICABLE"
        else:
            audit_stereo = render.audit_summary.get("stereo") if isinstance(render.audit_summary, dict) else None
            has_stereo_marking = isinstance(audit_stereo, dict) and audit_stereo.get("has_stereo_marking") is True
            base["rdkit_stereo_status"] = "RDKIT_STEREO_PASS" if has_stereo_marking else "RDKIT_STEREO_MARKING_MISSING"
        provenance.append(
            {
                "evidence_id": f"visual-rdkit-render-{sha256_value([structure_id, rendered_hash])[:16]}",
                "producer": self.stage_id,
                "source_type": "RDKIT_2D_RENDER",
                "source_ref": rendered_path_string or str(rendered_path),
                "source_hash": rendered_hash,
                "page": None,
                "bbox": None,
                "field_paths": ["reviews.rendered_structure_path"],
                "notes": f"RDKit version: {render.rdkit_version or 'unknown'}",
            }
        )
        bundle = self._blind_bundle(
            base=base,
            validated=validated,
            resolved=resolved,
            crop_qc=crop_qc,
            definitions=definitions,
            semantic_evidence=semantic_evidence,
            visible_abbreviation_reference=visible_abbreviation_reference if isinstance(resolved, dict) and resolved.get("selection_source") == "AI_PROPOSED" else None,
            asset_hashes={"original_figure": figure_hash, "structure_crop": structure_hash, "context_crop": context_hash, "rdkit_render": rendered_hash},
            rdkit_audit_summary=render.audit_summary,
        )
        bundle_path = (bundles_dir / f"{_safe_name(structure_id)}.json").resolve()
        atomic_write_json(bundle_path, bundle)
        base["review_bundle_path"] = str(bundle_path)
        base["visual_review_task_sha256"] = sha256_file(bundle_path)
        provenance.append(
            {
                "evidence_id": f"visual-bundle-{sha256_value(bundle)[:16]}",
                "producer": self.stage_id,
                "source_type": "BLINDED_VISUAL_REVIEW_BUNDLE",
                "source_ref": str(bundle_path),
                "source_hash": sha256_file(bundle_path),
                "page": None,
                "bbox": None,
                "field_paths": ["reviews.review_bundle_path"],
                "notes": "OCSR model origin and initial arbitration reasoning intentionally omitted.",
            }
        )
        if _symbols_require_human_review(definitions):
            base.update(
                {
                    "review_status": "HUMAN_REVIEW_REQUIRED",
                    "visual_outcome": "HUMAN_REVIEW_REQUIRED",
                    "ocsr_release_status": "HUMAN_REVIEW_REQUIRED",
                    "unexplained_differences": ["SYMBOL_DEFINITION_UNRESOLVED_OR_CONFLICT"],
                    "next_action": "HUMAN_REVIEW_REQUIRED",
                }
            )
            return base, provenance, [self._issue("SYMBOL_DEFINITION_UNRESOLVED_OR_CONFLICT", "Symbol evidence prohibits formal visual release.", structure_id)]
        programmatic = audit_model_source_graph(
            candidate=selected_candidate,
            rdkit_audit=render.audit_summary,
            abbreviation_registry_config_path=self.settings.abbreviation_registry_config_path,
            source_crop_path=Path(str(base["structure_crop_path"])),
        )
        if programmatic["status"] != "PROGRAMMATIC_SOURCE_GRAPH_PASS":
            programmatic = audit_depiction(source_crop=Path(str(base["structure_crop_path"])), rdkit_render=rendered_path)
        structural_audit_risks = self._structural_audit_risks(render.audit_summary)
        semantic_crosscheck_required = bool(semantic_evidence)
        programmatic["independent_structural_audit_required"] = bool(
            (self.settings.require_independent_structural_audit_for_high_risk and structural_audit_risks)
            or semantic_crosscheck_required
        )
        programmatic["independent_structural_audit_reasons"] = [
            *structural_audit_risks,
            *(["LABEL_BOUND_SEMANTIC_CROSSCHECK"] if semantic_crosscheck_required else []),
        ]
        base["programmatic_connectivity_audit"] = programmatic
        if (
            programmatic["status"] in {"PROGRAMMATIC_VISUAL_PASS", "PROGRAMMATIC_SOURCE_GRAPH_PASS"}
            and not programmatic["independent_structural_audit_required"]
        ):
            self._apply_programmatic_visual_pass(base, validated)
            validation_status = "VALID"
        else:
            reviewer_result = self.reviewer.review(bundle)
            validation_status = self._apply_reviewer_result(base, reviewer_result, bundle=bundle, validated=validated)
        if validation_status == "DEPICTION_ORIENTATION_REASON_REJECTED":
            base["orientation_retry_count"] = 1
            base["orientation_retry_status"] = "RETRY_REQUESTED"
            retry_bundle = self._orientation_retry_bundle(bundle)
            retry_bundle_path = (bundles_dir / f"{_safe_name(structure_id)}.orientation_retry.json").resolve()
            atomic_write_json(retry_bundle_path, retry_bundle)
            base["orientation_retry_bundle_path"] = str(retry_bundle_path)
            base["orientation_retry_task_sha256"] = sha256_file(retry_bundle_path)
            provenance.append(
                {
                    "evidence_id": f"visual-orientation-retry-{sha256_value(retry_bundle)[:16]}",
                    "producer": self.stage_id,
                    "source_type": "BLINDED_VISUAL_REVIEW_ORIENTATION_RETRY",
                    "source_ref": str(retry_bundle_path),
                    "source_hash": base["orientation_retry_task_sha256"],
                    "page": None,
                    "bbox": None,
                    "field_paths": ["reviews.orientation_retry_bundle_path"],
                    "notes": "One bounded retry after a direction-only mismatch claim.",
                }
            )
            retry_result = self.reviewer.review(retry_bundle)
            retry_status = self._apply_reviewer_result(base, retry_result, bundle=retry_bundle, validated=validated)
            base["orientation_retry_result_sha256"] = base["visual_review_result_sha256"]
            if retry_status == "VALID":
                base["orientation_retry_status"] = "RETRY_VALID"
            else:
                base.update(
                    {
                        "orientation_retry_status": "RETRY_EVIDENCE_INSUFFICIENT",
                        "visual_review_validation_status": "EVIDENCE_INSUFFICIENT",
                        "visual_review_validation_issues": list(
                            dict.fromkeys([*base["visual_review_validation_issues"], "DEPICTION_ORIENTATION_REASON_REJECTED"])
                        ),
                        "connectivity_review_status": "CONNECTIVITY_EVIDENCE_INSUFFICIENT",
                        "stereo_review_status": "STEREO_EVIDENCE_INSUFFICIENT",
                        "depiction_equivalence_status": "DEPICTION_COMPARISON_UNRESOLVED",
                        "review_status": "HUMAN_REVIEW_REQUIRED",
                        "visual_outcome": "VISUAL_EVIDENCE_INSUFFICIENT",
                        "ocsr_release_status": "HUMAN_REVIEW_REQUIRED",
                        "next_action": "HUMAN_REVIEW_REQUIRED",
                    }
                )
        self._apply_release_rule(base, validated)
        local_issues: list[dict[str, Any]] = []
        if not base["release_to_graph"]:
            local_issues.append(self._issue(base["review_status"], "Visual review did not satisfy the deterministic Reaction Graph release rule.", structure_id, next_action=base["next_action"]))
        return base, provenance, local_issues

    @staticmethod
    def _structural_audit_risks(audit_summary: dict[str, Any] | None) -> list[str]:
        """Classify drawings for which an image-overlap pass is not reliable.

        The check is deliberately graph-derived and release-neutral.  It
        routes the *existing* candidate to a blinded visual comparison; it
        neither generates nor alters a structure.  The selected categories
        directly cover the observed failure modes: off-by-one rings/chains,
        aromatic substitution positions, and stereochemical depictions.
        """

        summary = audit_summary if isinstance(audit_summary, dict) else {}
        risks: list[str] = []
        if int(summary.get("ring_count") or 0) > 0:
            risks.append("RING_TOPOLOGY")
        if isinstance(summary.get("substitution_positions"), list) and summary["substitution_positions"]:
            risks.append("RING_SUBSTITUTION_POSITION")
        if int(summary.get("explicit_double_bond_count") or 0) >= 2:
            risks.append("MULTIPLE_BOND_CHAIN_LENGTH")
        stereo = summary.get("stereo") if isinstance(summary.get("stereo"), dict) else {}
        if stereo.get("has_stereo_marking") is True:
            risks.append("STEREOCHEMISTRY")
        return risks

    @staticmethod
    def _apply_programmatic_visual_pass(base: dict[str, Any], validated: dict[str, Any]) -> None:
        """Project a conservative depiction match to the frozen review fields."""
        stereo_required = str(validated.get("stereo_status") or "") != "STEREO_NOT_APPLICABLE"
        stereo_model_pass = bool(base["programmatic_connectivity_audit"].get("stereo_model_pass"))
        for field in _NON_STEREO_MATCH_FIELDS:
            base[field] = True
        base.update(
            {
                "stereo_match": True if stereo_required and stereo_model_pass else None,
                "visual_skeleton_status": "PASS",
                "visual_elements_status": "PASS",
                "visual_substitution_positions_status": "PASS",
                "visual_bond_orders_status": "PASS",
                "visual_aromaticity_status": "PASS",
                "visual_stereo_status": "PASS" if stereo_required and stereo_model_pass else "UNRESOLVED" if stereo_required else "NOT_APPLICABLE",
                "connectivity_review_status": "CONNECTIVITY_VISUAL_PASS",
                "stereo_review_status": "STEREO_VISUAL_PASS" if stereo_required and stereo_model_pass else "STEREO_UNRESOLVED" if stereo_required else "STEREO_NOT_APPLICABLE",
                "depiction_equivalence_status": "DEPICTION_EQUIVALENT",
                "mismatch_categories": [],
                "anchor_comparisons": [],
                "subgraph_equivalence": {"subgraph_equivalence_status": "NOT_APPLICABLE", "exchangeable_subgraph_pairs": [], "non_equivalent_subgraph_conflicts": []},
                "mismatch_evidence": [],
                "missing_in_render": [],
                "extra_in_render": [],
                "unexplained_differences": [],
                "review_status": "VISUAL_REVIEW_PASS" if (not stereo_required or stereo_model_pass) else "VISUAL_CONNECTIVITY_PASS",
                "visual_outcome": "VISUAL_EXACT_MATCH" if (not stereo_required or stereo_model_pass) else "VISUAL_STEREO_UNRESOLVED",
                "ocsr_release_status": "NOT_EVALUATED",
                "next_action": "ALLOW_REACTION_GRAPH",
                "confidence": next((item.get("score") for item in base["programmatic_connectivity_audit"].get("checks", []) if isinstance(item, dict) and item.get("id") == "normalized_ink_dice"), None),
                "reviewer_model": "programmatic-depiction-audit-1.1.1",
                "visual_review_validation_status": "VALID",
                "visual_review_validation_issues": [],
                "visual_review_result_sha256": sha256_value(base["programmatic_connectivity_audit"]),
            }
        )

    @staticmethod
    def _role(validated: dict[str, Any], resolved: dict[str, Any] | None, segment: dict[str, Any] | None) -> str:
        for item in (resolved, segment, validated):
            if isinstance(item, dict):
                for key in ("reaction_role", "participant_role", "source_reaction_role"):
                    value = item.get(key)
                    if isinstance(value, str) and value:
                        return value.casefold()
        return "unknown"

    @staticmethod
    def _base_record(
        *,
        structure_id: str,
        segment_id: str,
        figure_id: str | None,
        label: object,
        role: str,
        original_crop_path: str | None,
        structure_crop_path: str | None,
        context_crop_path: str | None,
        validated: dict[str, Any],
        resolved: dict[str, Any] | None,
        evidence_refs: list[str],
    ) -> dict[str, Any]:
        return {
            "structure_id": structure_id,
            "segment_id": segment_id,
            "figure_id": figure_id,
            "compound_label": label if isinstance(label, str) else None,
            "reaction_role": role,
            "original_crop_path": original_crop_path,
            "structure_crop_path": structure_crop_path,
            "context_crop_path": context_crop_path,
            "rendered_structure_path": None,
            "review_bundle_path": None,
            "scaffold_match": None,
            "atom_elements_match": None,
            "substituent_identity_match": None,
            "substituent_position_match": None,
            "bond_order_match": None,
            "aromaticity_match": None,
            "charge_match": None,
            "component_count_match": None,
            "abbreviation_match": None,
            "stereo_match": None,
            "visual_skeleton_status": "UNRESOLVED",
            "visual_elements_status": "UNRESOLVED",
            "visual_substitution_positions_status": "UNRESOLVED",
            "visual_bond_orders_status": "UNRESOLVED",
            "visual_aromaticity_status": "AROMATICITY_UNRESOLVED",
            "visual_stereo_status": "UNRESOLVED",
            "programmatic_connectivity_audit": {"status": "NOT_RUN", "checks": []},
            "source_aromaticity_observations": [],
            "source_anchor_observations": [],
            "stereo_geometry_observations": [],
            "semantic_evidence_assessments": [],
            "rdkit_audit_summary": None,
            "missing_in_render": [],
            "extra_in_render": [],
            "unexplained_differences": [],
            "review_status": "HUMAN_REVIEW_REQUIRED",
            "visual_outcome": "NOT_REVIEWED",
            "ocsr_release_status": "NOT_EVALUATED",
            "secondary_escalation_required": False,
            "secondary_escalation_reasons": [],
            "secondary_model_requirement": "NOT_REQUIRED",
            "secondary_model_status": _secondary_model_status(resolved),
            "confidence": None,
            "evidence_refs": evidence_refs,
            "reviewer_model": None,
            "prompt_version": PROMPT_VERSION,
            "rdkit_connectivity_status": "RDKIT_CONNECTIVITY_PASS" if validated.get("release_connectivity") is True else "RDKIT_CONNECTIVITY_FAIL",
            # Replaced after the immutable RDKit back-render is available.
            # It must not inherit the upstream release decision, because that
            # decision may itself await the visual evidence recorded here.
            "rdkit_stereo_status": "RDKIT_STEREO_AUDIT_PENDING",
            "visual_stereo_pass": False,
            "release_status": "BLOCKED",
            "release_to_graph": False,
            "next_action": "HUMAN_REVIEW_REQUIRED",
            "connectivity_review_status": "CONNECTIVITY_EVIDENCE_INSUFFICIENT",
            "stereo_review_status": "STEREO_EVIDENCE_INSUFFICIENT",
            "depiction_equivalence_status": "DEPICTION_COMPARISON_UNRESOLVED",
            "mismatch_categories": [],
            "anchor_comparisons": [],
            "subgraph_equivalence": {
                "subgraph_equivalence_status": "UNRESOLVED",
                "exchangeable_subgraph_pairs": [],
                "non_equivalent_subgraph_conflicts": [],
            },
            "mismatch_evidence": [],
            "visual_review_validation_status": "NOT_VALIDATED",
            "visual_review_validation_issues": [],
            "visual_review_task_sha256": None,
            "visual_review_result_sha256": None,
            "source_crop_sha256": None,
            "rdkit_render_sha256": None,
            "orientation_retry_count": 0,
            "orientation_retry_status": "NOT_REQUIRED",
            "orientation_retry_bundle_path": None,
            "orientation_retry_task_sha256": None,
            "orientation_retry_result_sha256": None,
            "visual_review_queue_sha256": None,
            "_selection_source": resolved.get("selection_source") if isinstance(resolved, dict) else "NONE",
            "_raw_smiles": resolved.get("selected_smiles") if isinstance(resolved, dict) and isinstance(resolved.get("selected_smiles"), str) else None,
        }

    @staticmethod
    def _blind_bundle(*, base: dict[str, Any], validated: dict[str, Any], resolved: dict[str, Any] | None, crop_qc: dict[str, Any] | None, definitions: list[dict[str, Any]], semantic_evidence: list[dict[str, Any]], visible_abbreviation_reference: dict[str, Any] | None, asset_hashes: dict[str, str | None], rdkit_audit_summary: dict[str, Any] | None) -> dict[str, Any]:
        """The only payload seen by the independent reviewer.

        Candidate identities, model origin, and prior arbitration reasoning are
        omitted to reduce confirmation bias.  A real command reviewer receives
        ``source_observation_task`` first.  That task contains no structure
        string, render, or candidate-derived graph facts.  Only after it has
        recorded source evidence may it receive the comparison task.
        """
        review_topology = topology_reference(rdkit_audit_summary)
        stereo_anchor_present = any(
            isinstance(anchor, dict) and anchor.get("anchor_type") == "STEREO_CENTER_OR_BOND"
            for anchor in review_topology.get("anchors", [])
        )
        bundle = {
            "bundle_schema": "chem_workflow.visual_review_bundle",
            "bundle_version": PROMPT_VERSION,
            "review_id": f"visual:{base['structure_id']}",
            "structure_id": base["structure_id"],
            "structure_context": {
                "compound_label": base["compound_label"],
                "reaction_role": base["reaction_role"],
                "figure_id": base["figure_id"],
            },
            "semantic_evidence": semantic_evidence,
            "images": [
                {"role": "original_figure", "path": base["original_crop_path"], "sha256": asset_hashes.get("original_figure")},
                {"role": "context_crop", "path": base["context_crop_path"], "sha256": asset_hashes.get("context_crop")},
                {"role": "structure_crop", "path": base["structure_crop_path"], "sha256": asset_hashes.get("structure_crop")},
                {"role": "rdkit_render", "path": base["rendered_structure_path"], "sha256": asset_hashes.get("rdkit_render")},
            ],
            "symbol_definitions": [_neutral_symbol_definition(item) for item in definitions],
                "source_observation_task": {
                "image_roles": ["original_figure", "context_crop", "structure_crop"],
                    "instructions": [
                    "Inspect the supplied source images and label-bound paper/SI text before seeing any RDKit render or structure string.",
                    "Treat semantic_evidence as corroborating source evidence, not as authority to reconstruct a molecule. Use it to flag a visible contradiction in ring size, chain continuation, aryl attachment position, named ester group, or reported stereochemistry; do not infer omitted bonds or create a SMILES.",
                    "Identify visible local anchors by chemical feature, ring membership, bond endpoint, or stereochemical mark; never name an anchor by left/right/up/down position.",
                    "For every visible wedge, hashed wedge, or stereogenic double-bond mark, record its source bbox, mark type, local attachment relationship, and confidence. Do not infer an absolute R/S descriptor from pixels.",
                    "For every visible ring, count visible alternating double bonds and record their positions.",
                    "A six-membered outline, a bromine substituent, or chemical expectation is not aromaticity evidence.",
                        "Use AROMATICITY_UNRESOLVED when visible bond order evidence is insufficient.",
                        "For every visible ring, count the drawn vertices and record its local attachment environment; do not substitute a generic whole-molecule statement for a ring observation.",
                    "For every carbonyl and every visible ring substituent, trace its immediate attachment bond and distinguish chain continuation from a ring vertex. This is required to detect one-carbon chain and aryl-regioisomer errors.",
                ],
                "output_contract": {
                    "source_read_first": True,
                    "ring_observation_fields": ["ring_id", "bbox", "visible_double_bond_count", "double_bond_position_evidence", "aromaticity_observation", "aromaticity_evidence_kind", "evidence"],
                    "source_anchor_observation_fields": ["anchor_id", "source_region", "observed_feature", "confidence"],
                    "source_stereo_observation_fields": ["source_region", "source_mark", "observed_feature", "confidence"],
                },
            },
                "candidate_comparison_task": {
                "image_roles": ["original_figure", "context_crop", "structure_crop", "rdkit_render"],
                "instructions": [
                    "Compare molecular graph relationships, not absolute image direction. Ignore global rotation, translation, layout, ring orientation, and non-stereo mirror depictions.",
                    "Describe substituents by their anchor, ring or chain membership, attachment environment, graph distance, and bond order; never use left/right/up/down as a mismatch reason.",
                    "Report connectivity, stereo, and depiction equivalence separately. A depiction orientation change is not a connectivity mismatch.",
                        "For every RDKit stereo anchor, bind the frozen source wedge/hash observation to a source and render bbox. Record source_mark, render_mark, and SAME_CONFIGURATION or OPPOSITE_CONFIGURATION from the local attachment relationship. Different wedge styles are not a mismatch by themselves.",
                        "A CONNECTIVITY_VISUAL_PASS must contain a MATCH anchor comparison for every listed molecular component, unique heteroatom, ring system, and ring-substitution point. For a ring anchor state its visible vertex count; for a substitution anchor state the attached exterior group and ring attachment relationship. Do not use a blanket component-level assertion.",
                    "Return one semantic_evidence_assessments entry for every semantic_evidence record. A contradiction in a named ring size, chain length, aryl locant, ester group, or reported stereochemistry must be CONTRADICTION_WITH_RENDER and cannot accompany CONNECTIVITY_VISUAL_PASS.",
                    "Do not create, repair, or select any molecular structure or SMILES.",
                ],
            },
            "crop_qc_summary": {
                "status": crop_qc.get("status") if isinstance(crop_qc, dict) else None,
                "special_type": crop_qc.get("special_type") if isinstance(crop_qc, dict) else None,
                "release_to_ocsr": crop_qc.get("release_to_ocsr") if isinstance(crop_qc, dict) else None,
            },
            "validation_summary": {
                "formal_charge": validated.get("formal_charge"),
                "fragment_count": validated.get("fragment_count"),
                "component_type": validated.get("component_type"),
                # A file reviewer can only verify stereo when the frozen
                # graph-derived topology actually exposes a stereo anchor.
                # ``stereo_status`` may be unresolved upstream; treating that
                # as a visible stereo target creates an impossible review
                # contract with no anchor a reviewer can bind.
                "stereo_present": stereo_anchor_present,
                "render_source": "RDKit canonical 2D rendering",
            },
            "topology_reference": review_topology,
            "arbitration_summary": {
                "selection_eligible": True,
                "selection_reasoning_visible": False,
                "ocrs_model_origin_visible": False,
            },
            "required_checks": ["connectivity_review_status", "stereo_review_status", "stereo_geometry_observations", "depiction_equivalence_status", "complete_connectivity_anchor_coverage", "anchor_comparisons", "subgraph_equivalence"],
            "review_output_contract": {
                "allowed_connectivity_statuses": sorted(CONNECTIVITY_REVIEW_STATUS),
                "allowed_stereo_statuses": sorted(STEREO_REVIEW_STATUS),
                "allowed_depiction_statuses": sorted(DEPICTION_EQUIVALENCE_STATUS),
                "forbidden": ["SMILES", "candidate selection", "release decision", "structure modification", "absolute screen direction as mismatch evidence"],
                "stereo_geometry_observation_fields": ["anchor_id", "status", "geometry_type", "source_region", "render_region", "source_mark", "render_mark", "configuration_relation", "local_relationship_description", "confidence"],
            },
        }
        if visible_abbreviation_reference is not None:
            bundle["visible_abbreviation_reference"] = visible_abbreviation_reference
            bundle["candidate_comparison_task"]["instructions"].append(
                "For any source label that is visibly present and listed in visible_abbreviation_reference, compare it against the listed fixed visual expansion. This is evidence for compressed-vs-expanded depiction equivalence only; it does not authorize a molecular graph, candidate selection, or release."
            )
        return bundle

    @staticmethod
    def _orientation_retry_bundle(bundle: dict[str, Any]) -> dict[str, Any]:
        """Create one bounded re-review task after an orientation-only claim."""

        comparison = bundle.get("candidate_comparison_task")
        retry_comparison = dict(comparison) if isinstance(comparison, dict) else {}
        prior_instructions = retry_comparison.get("instructions")
        retry_comparison["instructions"] = [
            *(prior_instructions if isinstance(prior_instructions, list) else []),
            "The previous mismatch reason used only image orientation or layout and was rejected. Reassess using anchors, attachment relationships, ring topology, bond order, atom/charge evidence, and stereo only. If these cannot be stated, return evidence insufficient.",
        ]
        return {**bundle, "review_id": f"{bundle.get('review_id', 'visual')}:orientation-retry", "candidate_comparison_task": retry_comparison}

    def _apply_reviewer_result(self, base: dict[str, Any], result: VisualReviewerResult, *, bundle: dict[str, Any], validated: dict[str, Any]) -> str:
        status_map = {
            "NOT_CONFIGURED": "REVIEWER_NOT_CONFIGURED",
            "TIMEOUT": "REVIEWER_TIMEOUT",
            "FAILED": "REVIEWER_FAILED",
            "INVALID": "REVIEWER_INVALID_OUTPUT",
            "SCOPE_VIOLATION": "REVIEWER_SCOPE_VIOLATION",
        }
        if result.status != "SUCCESS" or not isinstance(result.review, dict):
            base.update(
                {
                    "review_status": status_map.get(result.status, "REVIEWER_INVALID_OUTPUT"),
                    "visual_outcome": "HUMAN_REVIEW_REQUIRED",
                    "ocsr_release_status": "HUMAN_REVIEW_REQUIRED",
                    "unexplained_differences": [str(result.error_code or "VISUAL_REVIEW_NOT_AVAILABLE")],
                    "next_action": "HUMAN_REVIEW_REQUIRED",
                    "visual_review_validation_status": "NOT_VALIDATED",
                    "visual_review_validation_issues": [str(result.error_code or "VISUAL_REVIEW_NOT_AVAILABLE")],
                }
            )
            return "NOT_VALIDATED"
        review = result.review
        base["visual_review_result_sha256"] = sha256_value(review)
        reference = bundle.get("topology_reference")
        validation = validate_topology_review(
            review,
            topology=reference if isinstance(reference, dict) else {},
            stereo_expected=str(validated.get("stereo_status") or "") != "STEREO_NOT_APPLICABLE",
        )
        base["visual_review_validation_status"] = validation.status
        base["visual_review_validation_issues"] = list(validation.issues)
        if validation.status == "DEPICTION_ORIENTATION_REASON_REJECTED":
            base.update(
                {
                    "review_status": "DEPICTION_ORIENTATION_REASON_REJECTED",
                    "visual_outcome": "VISUAL_EVIDENCE_INSUFFICIENT",
                    "ocsr_release_status": "HUMAN_REVIEW_REQUIRED",
                    "unexplained_differences": list(validation.issues),
                    "next_action": "HUMAN_REVIEW_REQUIRED",
                }
            )
            return validation.status
        if validation.status != "VALID" or validation.normalized_review is None:
            base.update(
                {
                    "review_status": "REVIEWER_INVALID_OUTPUT",
                    "visual_outcome": "HUMAN_REVIEW_REQUIRED",
                    "ocsr_release_status": "HUMAN_REVIEW_REQUIRED",
                    "unexplained_differences": list(validation.issues) or ["TOPOLOGY_REVIEW_VALIDATION_FAILED"],
                    "next_action": "HUMAN_REVIEW_REQUIRED",
                }
            )
            return validation.status
        review = validation.normalized_review
        semantic_assessments = review.get("semantic_evidence_assessments")
        semantic_issues = _semantic_assessment_issues(
            semantic_assessments,
            bundle.get("semantic_evidence"),
            connectivity_status=review.get("connectivity_review_status"),
        )
        if semantic_issues:
            base.update(
                {
                    "review_status": "REVIEWER_INVALID_OUTPUT",
                    "visual_outcome": "HUMAN_REVIEW_REQUIRED",
                    "ocsr_release_status": "HUMAN_REVIEW_REQUIRED",
                    "unexplained_differences": semantic_issues,
                    "next_action": "HUMAN_REVIEW_REQUIRED",
                    "visual_review_validation_status": "REVIEWER_INVALID_OUTPUT",
                    "visual_review_validation_issues": semantic_issues,
                }
            )
            return "REVIEWER_INVALID_OUTPUT"
        base["semantic_evidence_assessments"] = list(semantic_assessments)
        source_observations = review.get("source_aromaticity_observations")
        has_controlled_abbreviation_reference = isinstance(bundle.get("visible_abbreviation_reference"), dict)
        if not isinstance(source_observations, list) or not _valid_source_aromaticity_observations(source_observations, allow_controlled_abbreviation_reference=has_controlled_abbreviation_reference):
            base.update({"review_status": "REVIEWER_INVALID_OUTPUT", "visual_outcome": "HUMAN_REVIEW_REQUIRED", "ocsr_release_status": "HUMAN_REVIEW_REQUIRED", "unexplained_differences": ["REVIEWER_SOURCE_AROMATICITY_OBSERVATIONS_INVALID"], "next_action": "HUMAN_REVIEW_REQUIRED", "visual_review_validation_status": "REVIEWER_INVALID_OUTPUT", "visual_review_validation_issues": ["REVIEWER_SOURCE_AROMATICITY_OBSERVATIONS_INVALID"]})
            return "REVIEWER_INVALID_OUTPUT"
        base["source_aromaticity_observations"] = source_observations
        reference = bundle.get("topology_reference") if isinstance(bundle.get("topology_reference"), dict) else {}
        known_anchor_ids = {str(item.get("anchor_id")) for item in reference.get("anchors", []) if isinstance(item, dict) and isinstance(item.get("anchor_id"), str)}
        source_anchor_observations = review.get("source_anchor_observations")
        if not _valid_source_anchor_observations(source_anchor_observations, known_anchor_ids):
            base.update({"review_status": "REVIEWER_INVALID_OUTPUT", "visual_outcome": "HUMAN_REVIEW_REQUIRED", "ocsr_release_status": "HUMAN_REVIEW_REQUIRED", "unexplained_differences": ["REVIEWER_SOURCE_ANCHOR_OBSERVATIONS_INVALID"], "next_action": "HUMAN_REVIEW_REQUIRED", "visual_review_validation_status": "REVIEWER_INVALID_OUTPUT", "visual_review_validation_issues": ["REVIEWER_SOURCE_ANCHOR_OBSERVATIONS_INVALID"]})
            return "REVIEWER_INVALID_OUTPUT"
        base["source_anchor_observations"] = source_anchor_observations
        stereo_geometry_observations = review.get("stereo_geometry_observations")
        if not isinstance(stereo_geometry_observations, list):
            base.update({"review_status": "REVIEWER_INVALID_OUTPUT", "visual_outcome": "HUMAN_REVIEW_REQUIRED", "ocsr_release_status": "HUMAN_REVIEW_REQUIRED", "unexplained_differences": ["REVIEWER_STEREO_GEOMETRY_OBSERVATIONS_INVALID"], "next_action": "HUMAN_REVIEW_REQUIRED", "visual_review_validation_status": "REVIEWER_INVALID_OUTPUT", "visual_review_validation_issues": ["REVIEWER_STEREO_GEOMETRY_OBSERVATIONS_INVALID"]})
            return "REVIEWER_INVALID_OUTPUT"
        base["stereo_geometry_observations"] = stereo_geometry_observations
        for field in ("missing_in_render", "extra_in_render", "unexplained_differences"):
            values = review.get(field, [])
            if not isinstance(values, list) or not all(isinstance(value, str) for value in values):
                base.update({"review_status": "REVIEWER_INVALID_OUTPUT", "visual_outcome": "HUMAN_REVIEW_REQUIRED", "ocsr_release_status": "HUMAN_REVIEW_REQUIRED", "unexplained_differences": [f"REVIEWER_{field.upper()}_INVALID"], "next_action": "HUMAN_REVIEW_REQUIRED", "visual_review_validation_status": "REVIEWER_INVALID_OUTPUT", "visual_review_validation_issues": [f"REVIEWER_{field.upper()}_INVALID"]})
                return "REVIEWER_INVALID_OUTPUT"
            base[field] = values
        confidence = review.get("confidence")
        if confidence is not None and (not isinstance(confidence, (int, float)) or isinstance(confidence, bool) or not 0 <= confidence <= 1):
            base.update({"review_status": "REVIEWER_INVALID_OUTPUT", "visual_outcome": "HUMAN_REVIEW_REQUIRED", "ocsr_release_status": "HUMAN_REVIEW_REQUIRED", "unexplained_differences": ["REVIEWER_CONFIDENCE_INVALID"], "next_action": "HUMAN_REVIEW_REQUIRED", "visual_review_validation_status": "REVIEWER_INVALID_OUTPUT", "visual_review_validation_issues": ["REVIEWER_CONFIDENCE_INVALID"]})
            return "REVIEWER_INVALID_OUTPUT"
        base["confidence"] = float(confidence) if isinstance(confidence, (int, float)) and not isinstance(confidence, bool) else None
        base["reviewer_model"] = review.get("reviewer_model") if isinstance(review.get("reviewer_model"), str) else None
        base["prompt_version"] = review.get("prompt_version") if isinstance(review.get("prompt_version"), str) else PROMPT_VERSION
        base["connectivity_review_status"] = str(review["connectivity_review_status"])
        base["stereo_review_status"] = str(review["stereo_review_status"])
        base["depiction_equivalence_status"] = str(review["depiction_equivalence_status"])
        base["mismatch_categories"] = list(review["mismatch_categories"])
        base["anchor_comparisons"] = list(review["anchor_comparisons"])
        base["subgraph_equivalence"] = dict(review["subgraph_equivalence"])
        base["mismatch_evidence"] = list(review["mismatch_evidence"])
        base.update(
            _compatibility_match_fields(
                base["connectivity_review_status"], base["stereo_review_status"], base["mismatch_categories"]
            )
        )
        if (
            base["connectivity_review_status"] == "BOND_ORDER_MISMATCH"
            and any(item.get("aromaticity_observation") == "NON_AROMATIC" for item in source_observations if isinstance(item, dict))
            and isinstance(base.get("rdkit_audit_summary"), dict)
            and int(base["rdkit_audit_summary"].get("aromatic_ring_count") or 0) > 0
        ):
            base["aromaticity_match"] = False
        base["visual_outcome"] = _derived_visual_outcome(base["connectivity_review_status"], base["stereo_review_status"])
        base["visual_skeleton_status"] = _dimension_status(base["scaffold_match"])
        base["visual_elements_status"] = _dimension_status(base["atom_elements_match"])
        base["visual_substitution_positions_status"] = _dimension_status(base["substituent_position_match"])
        base["visual_bond_orders_status"] = _dimension_status(base["bond_order_match"])
        base["visual_aromaticity_status"] = _aromaticity_status(base["aromaticity_match"])
        base["visual_stereo_status"] = _dimension_status(base["stereo_match"])
        if base["stereo_review_status"] == "STEREO_NOT_APPLICABLE":
            base["visual_stereo_status"] = "NOT_APPLICABLE"
        if base["connectivity_review_status"] == "CONNECTIVITY_VISUAL_PASS" and any(base[field] is False for field in _NON_STEREO_MATCH_FIELDS):
            base.update({"review_status": "REVIEWER_INVALID_OUTPUT", "visual_outcome": "HUMAN_REVIEW_REQUIRED", "ocsr_release_status": "HUMAN_REVIEW_REQUIRED", "unexplained_differences": ["TOPOLOGY_AND_LEGACY_CONNECTIVITY_CONFLICT"], "next_action": "HUMAN_REVIEW_REQUIRED", "visual_review_validation_status": "REVIEWER_INVALID_OUTPUT", "visual_review_validation_issues": ["TOPOLOGY_AND_LEGACY_CONNECTIVITY_CONFLICT"]})
            return "REVIEWER_INVALID_OUTPUT"
        if base["connectivity_review_status"] in {"CONNECTIVITY_MISMATCH", "SUBSTITUENT_ATTACHMENT_MISMATCH", "BOND_ORDER_MISMATCH", "RING_TOPOLOGY_MISMATCH", "ATOM_OR_CHARGE_MISMATCH"} and not any(base[field] is False for field in _NON_STEREO_MATCH_FIELDS):
            base.update({"review_status": "REVIEWER_INVALID_OUTPUT", "visual_outcome": "HUMAN_REVIEW_REQUIRED", "ocsr_release_status": "HUMAN_REVIEW_REQUIRED", "unexplained_differences": ["TOPOLOGY_MISMATCH_WITHOUT_DIMENSION_EVIDENCE"], "next_action": "HUMAN_REVIEW_REQUIRED", "visual_review_validation_status": "REVIEWER_INVALID_OUTPUT", "visual_review_validation_issues": ["TOPOLOGY_MISMATCH_WITHOUT_DIMENSION_EVIDENCE"]})
            return "REVIEWER_INVALID_OUTPUT"
        if base["stereo_review_status"] in {"STEREO_MISMATCH", "MIRROR_DEPICTION_STEREO_RISK"} and base["stereo_match"] is not False:
            base.update({"review_status": "REVIEWER_INVALID_OUTPUT", "visual_outcome": "HUMAN_REVIEW_REQUIRED", "ocsr_release_status": "HUMAN_REVIEW_REQUIRED", "unexplained_differences": ["STEREO_MISMATCH_WITHOUT_STEREO_EVIDENCE"], "next_action": "HUMAN_REVIEW_REQUIRED", "visual_review_validation_status": "REVIEWER_INVALID_OUTPUT", "visual_review_validation_issues": ["STEREO_MISMATCH_WITHOUT_STEREO_EVIDENCE"]})
            return "REVIEWER_INVALID_OUTPUT"
        if base["visual_aromaticity_status"] == "MISMATCH" and not _has_aromaticity_mismatch_evidence(source_observations):
            base.update({"review_status": "REVIEWER_INVALID_OUTPUT", "visual_outcome": "HUMAN_REVIEW_REQUIRED", "ocsr_release_status": "HUMAN_REVIEW_REQUIRED", "unexplained_differences": ["AROMATICITY_MISMATCH_EVIDENCE_REQUIRED"], "next_action": "HUMAN_REVIEW_REQUIRED", "visual_review_validation_status": "REVIEWER_INVALID_OUTPUT", "visual_review_validation_issues": ["AROMATICITY_MISMATCH_EVIDENCE_REQUIRED"]})
            return "REVIEWER_INVALID_OUTPUT"
        if base["connectivity_review_status"] == "CONNECTIVITY_EVIDENCE_INSUFFICIENT" or any(base[field] is None for field in _NON_STEREO_MATCH_FIELDS):
            audit = self._programmatic_connectivity_audit(base=base, bundle=bundle, validated=validated)
            base["programmatic_connectivity_audit"] = audit
            if audit["status"] == "PROGRAMMATIC_CONNECTIVITY_AUDITED":
                # Candidate validity is useful and reproducible, but it does
                # not establish that the candidate is the structure depicted
                # in the source image.  Preserve that distinction here rather
                # than silently promoting it to a visual pass.
                base.update(
                    {
                        "review_status": "PROGRAMMATIC_CONNECTIVITY_AUDITED",
                        "visual_outcome": "PROGRAMMATIC_CONNECTIVITY_AUDITED",
                        "ocsr_release_status": "HUMAN_REVIEW_REQUIRED",
                        "unexplained_differences": [*base["unexplained_differences"], "SOURCE_DEPICTION_COMPARISON_NOT_COMPLETED"],
                        "next_action": "HUMAN_REVIEW_REQUIRED",
                    }
                )
                return "VALID"
            status = "VISUAL_AROMATICITY_UNRESOLVED" if base["visual_aromaticity_status"] == "AROMATICITY_UNRESOLVED" else "HUMAN_REVIEW_REQUIRED"
            base.update({"review_status": status, "visual_outcome": "VISUAL_EVIDENCE_INSUFFICIENT", "ocsr_release_status": "HUMAN_REVIEW_REQUIRED", "unexplained_differences": [*base["unexplained_differences"], "AROMATICITY_UNRESOLVED" if status == "VISUAL_AROMATICITY_UNRESOLVED" else "VISUAL_CHECK_INCOMPLETE"], "next_action": "HUMAN_REVIEW_REQUIRED"})
            _require_secondary_if_primary(base, "AROMATICITY_UNRESOLVED")
            return "VALID"
        if base["stereo_review_status"] == "STEREO_EVIDENCE_INSUFFICIENT":
            if base.get("_selection_source") == "MOLSCRIBE_PRIMARY":
                _require_secondary_if_primary(base, "VISUAL_EVIDENCE_INSUFFICIENT")
                base["next_action"] = "RETURN_TO_STRUCTURE_ARBITRATION" if base["secondary_model_status"] not in {"UNAVAILABLE", "DISABLED_BY_POLICY"} else "HUMAN_REVIEW_REQUIRED"
            else:
                base.update({"ocsr_release_status": "HUMAN_REVIEW_REQUIRED", "next_action": "HUMAN_REVIEW_REQUIRED"})
            base["review_status"] = "HUMAN_REVIEW_REQUIRED"
            return "VALID"
        has_difference = (
            base["connectivity_review_status"] != "CONNECTIVITY_VISUAL_PASS"
            or base["stereo_review_status"] in {"STEREO_MISMATCH", "MIRROR_DEPICTION_STEREO_RISK"}
        )
        if has_difference:
            failure_status = "VISUAL_BOND_ORDER_MISMATCH" if base["connectivity_review_status"] in {"BOND_ORDER_MISMATCH", "RING_TOPOLOGY_MISMATCH"} else "VISUAL_REVIEW_FAIL"
            update = {"review_status": failure_status, "next_action": "RETURN_TO_STRUCTURE_ARBITRATION"}
            if base.get("_selection_source") == "MOLSCRIBE_PRIMARY":
                _require_secondary_if_primary(base, "VISUAL_BOND_ORDER_MISMATCH" if failure_status == "VISUAL_BOND_ORDER_MISMATCH" else "VISUAL_MISMATCH")
                update.update({"secondary_escalation_required": base["secondary_escalation_required"], "secondary_escalation_reasons": base["secondary_escalation_reasons"], "secondary_model_requirement": base["secondary_model_requirement"], "ocsr_release_status": base["ocsr_release_status"]})
            else:
                update["ocsr_release_status"] = "DUAL_OCSR_CONFLICT"
            base.update(update)
        else:
            base.update({"review_status": "VISUAL_REVIEW_PASS", "next_action": "ALLOW_REACTION_GRAPH"})
        return "VALID"

    def _programmatic_connectivity_audit(self, *, base: dict[str, Any], bundle: dict[str, Any], validated: dict[str, Any]) -> dict[str, Any]:
        """Record deterministic candidate QA without claiming source-image match.

        This deliberately uses only already-frozen artifacts.  In particular,
        it does not inspect or repair a SMILES, and it cannot release a graph.
        """
        if not self.settings.programmatic_connectivity_audit:
            return {"status": "NOT_ENABLED", "checks": []}
        crop_summary = bundle.get("crop_qc_summary") if isinstance(bundle.get("crop_qc_summary"), dict) else {}
        audit_summary = base.get("rdkit_audit_summary") if isinstance(base.get("rdkit_audit_summary"), dict) else {}
        checks = {
            "crop_qc_released_to_ocsr": crop_summary.get("release_to_ocsr") is True,
            "rdkit_connectivity_pass": base.get("rdkit_connectivity_status") == "RDKIT_CONNECTIVITY_PASS",
            "canonical_candidate_present": isinstance(validated.get("canonical_smiles_isomeric"), str) and bool(validated["canonical_smiles_isomeric"]),
            "single_component": validated.get("fragment_count") in {None, 1},
            "backrender_completed": isinstance(base.get("rdkit_render_sha256"), str) and bool(audit_summary),
            "no_visual_mismatch_claim": not base.get("mismatch_categories") and not base.get("mismatch_evidence"),
        }
        status = "PROGRAMMATIC_CONNECTIVITY_AUDITED" if all(checks.values()) else "PROGRAMMATIC_AUDIT_INCOMPLETE"
        return {
            "status": status,
            "checks": [{"id": name, "passed": passed} for name, passed in checks.items()],
            "source_image_comparison": "NOT_PERFORMED",
            "release_to_graph": False,
        }

    @staticmethod
    def _apply_release_rule(base: dict[str, Any], validated: dict[str, Any]) -> None:
        stereo_required = str(validated.get("stereo_status") or "") != "STEREO_NOT_APPLICABLE"
        base["visual_stereo_pass"] = base["stereo_match"] is True if stereo_required else True
        passes = base["review_status"] in {"VISUAL_REVIEW_PASS", "VISUAL_CONNECTIVITY_PASS"} and base["rdkit_connectivity_status"] == "RDKIT_CONNECTIVITY_PASS"
        if stereo_required:
            passes = passes and base["visual_stereo_pass"] and base["rdkit_stereo_status"] == "RDKIT_STEREO_PASS"
        base["release_to_graph"] = bool(passes)
        base["release_status"] = "RELEASED" if passes else "BLOCKED"
        source = base.get("_selection_source")
        if passes:
            base["ocsr_release_status"] = (
                "SINGLE_OCSR_VISUAL_PASS"
                if source == "MOLSCRIBE_PRIMARY"
                else "AI_VISION_RDKIT_VISUAL_PASS"
                if source == "AI_PROPOSED"
                else "DUAL_OCSR_PASS"
            )
        if not passes and base["review_status"] in {"VISUAL_REVIEW_PASS", "VISUAL_CONNECTIVITY_PASS"}:
            if stereo_required and (base["stereo_match"] is None or base["rdkit_stereo_status"] != "RDKIT_STEREO_PASS"):
                base["review_status"] = "VISUAL_CONNECTIVITY_PASS"
                base["visual_stereo_status"] = "UNRESOLVED"
                base["visual_outcome"] = "VISUAL_STEREO_UNRESOLVED"
                _require_secondary_if_primary(base, "VISUAL_STEREO_UNRESOLVED")
                if source == "MOLSCRIBE_PRIMARY":
                    base["ocsr_release_status"] = "SECONDARY_MODEL_REQUIRED"
                    base["next_action"] = "RETURN_TO_STRUCTURE_ARBITRATION" if base["secondary_model_status"] not in {"UNAVAILABLE", "DISABLED_BY_POLICY"} else "HUMAN_REVIEW_REQUIRED"
                else:
                    base["ocsr_release_status"] = "HUMAN_REVIEW_REQUIRED"
                    base["next_action"] = "HUMAN_REVIEW_REQUIRED"
            else:
                base["review_status"] = "HUMAN_REVIEW_REQUIRED"
                base["unexplained_differences"] = [*base["unexplained_differences"], "RDKIT_OR_VISUAL_CONNECTIVITY_GATE_NOT_SATISFIED"]
                base["next_action"] = "HUMAN_REVIEW_REQUIRED"
                if base.get("ocsr_release_status") == "NOT_EVALUATED":
                    base["ocsr_release_status"] = "HUMAN_REVIEW_REQUIRED"

    @staticmethod
    def _issue(code: str, message: str, structure_id: str, **details: object) -> dict[str, Any]:
        return {"code": code, "message": message, "severity": "WARNING", "details": {"structure_id": structure_id, **details}}
