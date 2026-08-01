"""Evidence-bounded topology recovery without re-running upstream models.

This module is deliberately a resume *consumer*.  It validates the already
produced public artifacts and their checkpoints, classifies the remaining
evidence gaps, and prepares narrowly scoped review packets.  It never invokes
MinerU, OCR, OpenChemIE, an image detector, OCSR, RDKit, or a release module.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
import re
from typing import Any

from chem_workflow.interfaces.base_module import BaseModule, ModuleExecution
from chem_workflow.io import atomic_write_json, load_json, sha256_file, sha256_value
from chem_workflow.modules.topology_resume.physical_arrow_evidence import PhysicalArrowEvidenceBuilder, status_summary as arrow_status_summary
from chem_workflow.schemas import SCHEMA_REGISTRY
from chem_workflow.schemas.common import make_artifact, validate_artifact
from chem_workflow.schemas.reaction_topology import REACTION_TOPOLOGY_SCHEMA
from chem_workflow.schemas.scope_semantics import SCOPE_SEMANTICS_SCHEMA
from chem_workflow.schemas.topology_resume import (
    CAPTION_BINDING_AUDIT_SCHEMA,
    CAPTION_BINDING_AUDIT_SCHEMA_NAME,
    CAPTION_BINDINGS_SCHEMA,
    CAPTION_BINDINGS_SCHEMA_NAME,
    PHYSICAL_ARROW_RESOLUTION_SCHEMA,
    PHYSICAL_ARROW_RESOLUTION_SCHEMA_NAME,
    PHYSICAL_ARROW_CLUSTERS_SCHEMA,
    PHYSICAL_ARROW_CLUSTERS_SCHEMA_NAME,
    TEMPLATE_ARROW_REQUIREMENTS_SCHEMA,
    TEMPLATE_ARROW_REQUIREMENTS_SCHEMA_NAME,
    PHYSICAL_ARROW_CANDIDATES_SCHEMA,
    PHYSICAL_ARROW_CANDIDATES_SCHEMA_NAME,
    REFINED_ARROW_SHAFTS_SCHEMA,
    REFINED_ARROW_SHAFTS_SCHEMA_NAME,
    CLUSTERED_ARROWHEAD_CANDIDATES_SCHEMA,
    CLUSTERED_ARROWHEAD_CANDIDATES_SCHEMA_NAME,
    SHAFT_HEAD_ASSOCIATIONS_SCHEMA,
    SHAFT_HEAD_ASSOCIATIONS_SCHEMA_NAME,
    SCOPE_DIRECTION_INHERITANCE_SCHEMA,
    SCOPE_DIRECTION_INHERITANCE_SCHEMA_NAME,
    TOPOLOGY_ROOT_CAUSES_SCHEMA,
    TOPOLOGY_ROOT_CAUSES_SCHEMA_NAME,
    TOPOLOGY_DEPENDENCY_GRAPH_SCHEMA,
    TOPOLOGY_DEPENDENCY_GRAPH_SCHEMA_NAME,
    TOPOLOGY_REVIEW_DECISIONS_SCHEMA,
    TOPOLOGY_REVIEW_DECISIONS_SCHEMA_NAME,
    TOPOLOGY_REVIEW_DECISION_AUDIT_SCHEMA,
    TOPOLOGY_REVIEW_DECISION_AUDIT_SCHEMA_NAME,
    TEMPLATE_ROLE_RESOLUTION_SCHEMA,
    TEMPLATE_ROLE_RESOLUTION_SCHEMA_NAME,
    TOPOLOGY_FUSION_REPORT_SCHEMA,
    TOPOLOGY_FUSION_REPORT_SCHEMA_NAME,
    TOPOLOGY_REFUSION_REPORT_SCHEMA,
    TOPOLOGY_REFUSION_REPORT_SCHEMA_NAME,
    TOPOLOGY_RESUME_REPORT_SCHEMA,
    TOPOLOGY_RESUME_REPORT_SCHEMA_NAME,
    TOPOLOGY_TARGETED_REVIEW_QUEUE_SCHEMA,
    TOPOLOGY_TARGETED_REVIEW_QUEUE_SCHEMA_NAME,
    TOPOLOGY_UNRESOLVED_OBJECTS_SCHEMA,
    TOPOLOGY_UNRESOLVED_OBJECTS_SCHEMA_NAME,
)
from chem_workflow.statuses.common import ModuleStatus


RESOLVER_VERSION = "topology-resume-1.3.3"
_ALLOWED_UPSTREAM_STATUSES = {ModuleStatus.SUCCESS.value, ModuleStatus.REVIEW_REQUIRED.value, ModuleStatus.NO_DATA.value}
_REVIEW_ACTIONS = [
    "SELECT_EXISTING_LABEL_CANDIDATE",
    "SELECT_EXISTING_STRUCTURE_CANDIDATE",
    "CLASSIFY_TEMPLATE_OR_INSTANCE_LABEL",
    "ASSESS_ARROW_DIRECTION",
    "ARROWHEAD_DIRECTION_SELECTED",
    "TEMPLATE_ASSOCIATION_SELECTED",
    "ROI_MISALIGNED",
    "TOKEN_SPLIT_REQUIRED",
    "ASSESS_RESULT_LINE_OWNERSHIP",
    "ASSESS_ROI_OR_TOKEN_BOUNDARY",
    "EVIDENCE_INSUFFICIENT",
]


@dataclass(frozen=True)
class TopologyResumeSettings:
    document_layout_path: Path
    chemical_semantics_path: Path
    reaction_topology_path: Path
    figure_labels_path: Path
    figure_label_resolution_report_path: Path
    scope_cards_path: Path
    structure_label_mapping_path: Path
    scope_semantics_path: Path
    review_decisions_path: Path | None = None


@dataclass(frozen=True)
class VerifiedArtifact:
    path: Path
    data: dict[str, Any]
    envelope: dict[str, Any]
    source_sha256: str
    checkpoint_path: Path | None


def _public_checkpoint_path(path: Path, checkpoint_stage: str) -> Path:
    """Return the only permitted checkpoint location for a public projection."""

    # .../<run>/artifacts/<producer>/<projection>.json
    if path.parent.parent.name != "artifacts":
        raise ValueError(f"Bare projection is outside a run artifact directory: {path}")
    return path.parent.parent.parent / "checkpoints" / f"{checkpoint_stage}.json"


def _checkpoint_envelope(path: Path, expected_schema: str, checkpoint_stage: str) -> tuple[dict[str, Any], Path]:
    checkpoint_path = _public_checkpoint_path(path, checkpoint_stage)
    if not checkpoint_path.is_file():
        raise ValueError(f"Missing authoritative checkpoint for bare projection: {checkpoint_path}")
    checkpoint = load_json(checkpoint_path)
    if not isinstance(checkpoint, dict) or checkpoint.get("stage_id") != checkpoint_stage:
        raise ValueError(f"Checkpoint stage mismatch for {path}: expected {checkpoint_stage}")
    envelope = checkpoint.get("artifact")
    if not isinstance(envelope, dict):
        raise ValueError(f"Checkpoint has no formal artifact envelope: {checkpoint_path}")
    return envelope, checkpoint_path


def _validate_envelope(envelope: dict[str, Any], expected_schema: str, source: Path) -> dict[str, Any]:
    if envelope.get("schema_name") != expected_schema:
        raise ValueError(f"{source} schema mismatch: expected {expected_schema}, got {envelope.get('schema_name')}")
    schema = SCHEMA_REGISTRY.get(expected_schema)
    if schema is None:
        raise ValueError(f"Unregistered schema {expected_schema}")
    validate_artifact(envelope, schema)
    if envelope.get("status") not in _ALLOWED_UPSTREAM_STATUSES:
        raise ValueError(f"Resume input has non-recoverable status {envelope.get('status')}: {source}")
    payload = envelope.get("payload")
    if not isinstance(payload, dict) or envelope.get("data") != payload:
        raise ValueError(f"Envelope payload/data mismatch: {source}")
    fingerprints = envelope.get("input_fingerprints")
    if not isinstance(fingerprints, dict) or not fingerprints:
        raise ValueError(f"Resume input lacks input fingerprints: {source}")
    return payload


def _load_verified(path: Path, expected_schema: str, checkpoint_stage: str) -> VerifiedArtifact:
    """Load an envelope or prove a bare projection equals its checkpoint payload."""

    raw = load_json(path)
    if not isinstance(raw, dict):
        raise ValueError(f"Artifact is not a JSON object: {path}")
    checkpoint_path: Path | None = None
    if raw.get("schema_name") is None:
        companion = path.with_name(f"{path.stem}.artifact.json")
        if companion.is_file():
            candidate = load_json(companion)
            if not isinstance(candidate, dict):
                raise ValueError(f"Artifact companion is not a JSON object: {companion}")
            envelope = candidate
            checkpoint_path = companion
        else:
            envelope, checkpoint_path = _checkpoint_envelope(path, expected_schema, checkpoint_stage)
        payload = _validate_envelope(envelope, expected_schema, checkpoint_path)
        if sha256_value(raw) != sha256_value(payload):
            raise ValueError(f"Bare projection does not match authoritative checkpoint payload: {path}")
    else:
        envelope = raw
        payload = _validate_envelope(envelope, expected_schema, path)
    return VerifiedArtifact(path=path, data=payload, envelope=envelope, source_sha256=sha256_file(path), checkpoint_path=checkpoint_path)


def _path_or_none(value: object) -> Path | None:
    if not isinstance(value, str) or not value.strip():
        return None
    path = Path(value)
    return path if path.is_file() else None


def _bbox(value: object) -> list[float] | None:
    if not isinstance(value, list) or len(value) != 4:
        return None
    try:
        return [float(item) for item in value]
    except (TypeError, ValueError):
        return None


def _bbox_iou(left: list[float] | None, right: list[float] | None) -> float:
    """Return intersection-over-union for two existing figure-coordinate boxes."""

    if left is None or right is None:
        return 0.0
    ix1, iy1 = max(left[0], right[0]), max(left[1], right[1])
    ix2, iy2 = min(left[2], right[2]), min(left[3], right[3])
    intersection = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    if intersection <= 0.0:
        return 0.0
    left_area = max(0.0, left[2] - left[0]) * max(0.0, left[3] - left[1])
    right_area = max(0.0, right[2] - right[0]) * max(0.0, right[3] - right[1])
    union = left_area + right_area - intersection
    return intersection / union if union > 0.0 else 0.0


def _template_layout_topology_alignment(
    layout_objects: list[dict[str, Any]], topology_objects: list[dict[str, Any]], figure_id: str,
    known_topology_object_ids: set[str] | None = None,
) -> dict[str, dict[str, Any]]:
    """Bridge only exact or uniquely overlapping existing template objects.

    Figure layout and reaction topology are allowed to use distinct object-ID
    namespaces (for example ``segment:001`` and ``mol:001``).  Matching those
    strings is not evidence.  Conversely, a reciprocal, one-to-one >=0.80 IoU
    match within one Figure is an auditable relationship between two existing
    boxes.  Ambiguous or non-overlapping objects intentionally remain absent.
    """

    figure_layout = [
        item for item in layout_objects
        if item.get("region_role") == "TEMPLATE" and isinstance(item.get("structure_object_id"), str)
    ]
    figure_topology = [
        item for item in topology_objects
        if item.get("figure_id") == figure_id and isinstance(item.get("structure_object_id"), str)
    ]
    topology_ids = {
        *{str(item["structure_object_id"]) for item in figure_topology},
        *(known_topology_object_ids or set()),
    }
    alignments: dict[str, dict[str, Any]] = {}
    consumed_layout_ids: set[str] = set()

    # Exact public IDs remain valid even when a legacy fixture has no bboxes.
    for layout in figure_layout:
        layout_id = str(layout["structure_object_id"])
        if layout_id in topology_ids:
            alignments[layout_id] = {
                "layout_structure_object_id": layout_id,
                "topology_structure_object_id": layout_id,
                "alignment_status": "OBJECT_ID_EXACT",
                "bbox_iou": 1.0,
                "evidence_refs": [f"topology-layout-alignment:{layout_id}:{layout_id}"],
            }
            consumed_layout_ids.add(layout_id)

    proposals: list[tuple[float, str, str]] = []
    for layout in figure_layout:
        layout_id = str(layout["structure_object_id"])
        if layout_id in consumed_layout_ids:
            continue
        layout_box = _bbox(layout.get("bbox"))
        if layout_box is None:
            continue
        for topology in figure_topology:
            topology_id = str(topology["structure_object_id"])
            overlap = _bbox_iou(layout_box, _bbox(topology.get("bbox")))
            if overlap >= 0.80:
                proposals.append((overlap, layout_id, topology_id))

    by_layout: dict[str, list[tuple[float, str]]] = defaultdict(list)
    by_topology: dict[str, list[tuple[float, str]]] = defaultdict(list)
    for overlap, layout_id, topology_id in proposals:
        by_layout[layout_id].append((overlap, topology_id))
        by_topology[topology_id].append((overlap, layout_id))
    for layout_id, candidates in sorted(by_layout.items()):
        if len(candidates) != 1:
            continue
        overlap, topology_id = candidates[0]
        reciprocal = by_topology[topology_id]
        if len(reciprocal) != 1 or reciprocal[0][1] != layout_id:
            continue
        alignments[topology_id] = {
            "layout_structure_object_id": layout_id,
            "topology_structure_object_id": topology_id,
            "alignment_status": "BBOX_ONE_TO_ONE",
            "bbox_iou": round(overlap, 6),
            "evidence_refs": [f"topology-layout-alignment:{layout_id}:{topology_id}"],
        }
    return alignments


def _unique_strings(values: object) -> list[str]:
    if not isinstance(values, list):
        return []
    return list(dict.fromkeys(str(value) for value in values if isinstance(value, str) and value))


def _category_from_row(row: dict[str, Any]) -> tuple[str, str]:
    reason = str(row.get("reason") or "").upper()
    status = str(row.get("status") or "").upper()
    if "DUPLICATE" in reason or "DUPLICATE" in status or status == "LABEL_CONFLICT":
        return "DUPLICATE_LABEL_CONFLICT", "RESOLVE_DUPLICATE_LABEL_EVIDENCE"
    if "ROLE" in reason or "ROLE" in status:
        return "LABEL_ROLE_CONFLICT", "REVIEW_TEMPLATE_AND_INSTANCE_ROLE"
    if "RESULT_LINE" in reason or "RESULT_LINE" in status or "TOKEN" in reason:
        return "RESULT_LINE_SPLIT_UNRESOLVED", "TARGETED_RESULT_LINE_TOKEN_REVIEW"
    if "STRUCTURE" in reason or "BINDING" in reason or "INSTANCE" in status:
        return "STRUCTURE_RESULT_BINDING_UNRESOLVED", "TARGETED_STRUCTURE_RESULT_BINDING_REVIEW"
    return "OCR_TOKEN_UNRESOLVED", "TARGETED_OCR_TOKEN_REVIEW"


def _unresolved_row(
    row: dict[str, Any], *, source: str, category: str | None = None, next_action: str | None = None,
    figure_id: str | None = None, scope_card_id: str | None = None,
) -> dict[str, Any]:
    detected_category, detected_action = _category_from_row(row)
    candidate_values = row.get("current_candidates")
    if not isinstance(candidate_values, list):
        candidate_values = row.get("candidate_structure_ids") or row.get("binding_candidates") or []
    competing = row.get("competing_candidates")
    if not isinstance(competing, list):
        competing = row.get("competing_label_ids") or []
    object_id = row.get("object_id") or row.get("label_id") or row.get("binding_id") or row.get("scope_card_id") or row.get("topology_reaction_id")
    return {
        "object_id": str(object_id or f"resume-{sha256_value(row)[:16]}"),
        "figure_id": figure_id or row.get("figure_id"),
        "scope_card_id": scope_card_id or row.get("scope_card_id"),
        "current_candidates": deepcopy(candidate_values) if isinstance(candidate_values, list) else [],
        "competing_candidates": deepcopy(competing) if isinstance(competing, list) else [],
        "failure_category": category or detected_category,
        "evidence_refs": _unique_strings(row.get("evidence_refs")),
        "required_next_action": next_action or detected_action,
        "source": source,
        "upstream_status": row.get("status"),
        "upstream_reason": row.get("reason"),
    }


def _linked_artifact(path: Path | None, expected_schema: str) -> VerifiedArtifact | None:
    """Read only existing FigureLabelResolver sidecars; never invoke a producer."""

    if path is None or not path.is_file():
        return None
    raw = load_json(path)
    if not isinstance(raw, dict) or raw.get("schema_name") != expected_schema:
        return None
    schema = SCHEMA_REGISTRY.get(expected_schema)
    if schema is None:
        return None
    validate_artifact(raw, schema)
    data = _validate_envelope(raw, expected_schema, path)
    return VerifiedArtifact(path=path, data=data, envelope=raw, source_sha256=sha256_file(path), checkpoint_path=None)


def _arrow_source_type(value: object) -> str:
    """Normalize the evidence source without upgrading image-only evidence."""

    source = str(value or "").casefold()
    if "vector" in source or "pdf" in source and "arrow" in source:
        return "PDF_VECTOR_ARROW"
    if "rxnscribe" in source:
        return "RXNSCRIBE_ARROW"
    if source:
        return "IMAGE_ARROW_GEOMETRY"
    return "UNKNOWN_ARROW_SOURCE"


def _direction_vector(direction: object, bbox: list[float] | None) -> tuple[list[float] | None, list[float] | None, list[float] | None]:
    """Project endpoints solely from an already detected physical shaft bbox."""

    if bbox is None:
        return None, None, None
    left, top, right, bottom = bbox
    mid_x, mid_y = (left + right) / 2.0, (top + bottom) / 2.0
    endpoints = {
        "LEFT_TO_RIGHT": ([left, mid_y], [right, mid_y], [1.0, 0.0]),
        "RIGHT_TO_LEFT": ([right, mid_y], [left, mid_y], [-1.0, 0.0]),
        "TOP_TO_BOTTOM": ([mid_x, top], [mid_x, bottom], [0.0, 1.0]),
        "BOTTOM_TO_TOP": ([mid_x, bottom], [mid_x, top], [0.0, -1.0]),
    }
    return endpoints.get(str(direction), (None, None, None))


def _physical_arrow_resolution(topology: dict[str, Any]) -> list[dict[str, Any]]:
    """Expose existing arrow geometry as template-level physical evidence.

    An inferred connector is deliberately retained as a candidate but never
    promoted to a physical arrow.  The function neither draws nor repairs an
    arrow; it only re-expresses evidence already present in reaction_topology.
    """

    reactions_by_arrow: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for reaction in topology.get("figure_reactions", []):
        if isinstance(reaction, dict):
            for arrow_id in _unique_strings(reaction.get("arrow_ids")):
                reactions_by_arrow[arrow_id].append(reaction)
    records: list[dict[str, Any]] = []
    for arrow in topology.get("arrow_objects", []):
        if not isinstance(arrow, dict) or not isinstance(arrow.get("arrow_id"), str):
            continue
        bbox = _bbox(arrow.get("bbox"))
        source_type = _arrow_source_type(arrow.get("detection_source"))
        direction = str(arrow.get("direction") or "UNKNOWN")
        raw_status = str(arrow.get("status") or "")
        linked = reactions_by_arrow.get(arrow["arrow_id"], [])
        if len(linked) > 1:
            status = "MULTIPLE_ARROW_CONFLICT"
        elif raw_status == "ARROW_DETECTED" and bbox is not None and direction != "UNKNOWN":
            status = "PHYSICAL_ARROW_DIRECTION_CONFIRMED"
        elif raw_status == "ARROW_DETECTED" and bbox is not None:
            status = "ARROW_SHAFT_FOUND_HEAD_UNRESOLVED"
        else:
            status = "ARROW_DIRECTION_UNRESOLVED"
        start_point, end_point, vector = _direction_vector(direction, bbox) if status == "PHYSICAL_ARROW_DIRECTION_CONFIRMED" else (None, None, None)
        records.append({
            "arrow_id": arrow["arrow_id"],
            "figure_id": arrow.get("figure_id"),
            "template_reaction_ids": [item.get("reaction_id") for item in linked],
            "source_type": source_type,
            "shaft_bbox": bbox,
            # A shaft endpoint is not an observed arrowhead; leave it unknown.
            "arrowhead_bbox": None,
            "start_point": start_point,
            "end_point": end_point,
            "direction_vector": vector,
            "direction": direction if status == "PHYSICAL_ARROW_DIRECTION_CONFIRMED" else "UNKNOWN",
            "confidence": arrow.get("raw_score"),
            "evidence_refs": _unique_strings(arrow.get("evidence_refs")),
            "arrow_status": status,
            "release_to_scope": False,
            "release_to_graph": False,
            "release_to_csv": False,
        })
    return records


def _template_arrow_index(records: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    index: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for arrow in records:
        for reaction_id in arrow.get("template_reaction_ids", []):
            if isinstance(reaction_id, str):
                index[reaction_id].append(arrow)
    return index


def _template_role_resolution(
    topology: dict[str, Any], layout: dict[str, Any], mapping: dict[str, Any], semantics: dict[str, Any],
    physical_arrow_records: list[dict[str, Any]] | None = None,
    reviewed_template_decision_ids: dict[str, list[str]] | None = None,
) -> list[dict[str, Any]]:
    """Resolve template roles from observed evidence and bounded review inputs."""

    layouts = {str(item.get("figure_id")): item for item in layout.get("figures", []) if isinstance(item, dict)}
    mappings_by_object: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in mapping.get("mappings", []):
        if not isinstance(item, dict) or item.get("mapping_status") != "MAPPING_CONFIRMED":
            continue
        object_id = item.get("figure_object_id") or item.get("structure_object_id")
        if isinstance(object_id, str):
            mappings_by_object[object_id].append(item)
    arrows = {str(item.get("arrow_id")): item for item in topology.get("arrow_objects", []) if isinstance(item, dict)}
    topology_objects = [item for item in topology.get("structure_objects", []) if isinstance(item, dict)]
    topology_objects_by_id = {
        str(item.get("structure_object_id")): item
        for item in topology_objects
        if isinstance(item.get("structure_object_id"), str)
    }
    physical_by_reaction = _template_arrow_index(physical_arrow_records or _physical_arrow_resolution(topology))
    figures = {str(item.get("figure_id")): item for item in topology.get("figures", []) if isinstance(item, dict)}
    scope_templates = [item for item in semantics.get("scope_relation_templates", []) if isinstance(item, dict) and item.get("status") == "SCOPE_RELATION_TEMPLATE_CONFIRMED"]
    reviewed_template_decision_ids = reviewed_template_decision_ids or {}
    records: list[dict[str, Any]] = []
    for reaction in topology.get("figure_reactions", []):
        if not isinstance(reaction, dict):
            continue
        figure_id = str(reaction.get("figure_id") or "")
        figure_layout = layouts.get(figure_id, {})
        layout_objects = [item for item in figure_layout.get("objects", []) if isinstance(item, dict)]
        reactants = _unique_strings(reaction.get("reactant_object_ids"))
        products = _unique_strings(reaction.get("product_object_ids"))
        template_alignment = _template_layout_topology_alignment(
            layout_objects, topology_objects, figure_id, set(reactants) | set(products),
        )
        template_ids = set(template_alignment)
        if not template_ids or not (set(reactants) | set(products)) & template_ids:
            continue
        template_id = f"template-{sha256_value({'figure': figure_id, 'reaction': reaction.get('reaction_id')})[:16]}"
        review_decision_ids = _unique_strings(reviewed_template_decision_ids.get(template_id, []))
        matching_arrows = [arrows[item] for item in _unique_strings(reaction.get("arrow_ids")) if item in arrows]
        physical_arrows = [
            item for item in physical_by_reaction.get(str(reaction.get("reaction_id")), [])
            if item.get("arrow_status") == "PHYSICAL_ARROW_DIRECTION_CONFIRMED"
        ]
        direction = physical_arrows[0].get("direction") if len(physical_arrows) == 1 else None
        def aligned_bindings(object_id: str) -> list[dict[str, Any]]:
            # Template participant identity is geometric and labels are
            # optional.  Do not let a global OCR label override a topology
            # object that itself records no local label evidence: it can be
            # an adjacent Scope-instance label.  A topology fixture that has
            # no label-status field retains its existing mapping behaviour.
            topology_object = topology_objects_by_id.get(object_id)
            if isinstance(topology_object, dict) and topology_object.get("label_status") in {"LABEL_UNRESOLVED", "LABEL_CONFLICT"}:
                return []
            direct = mappings_by_object.get(object_id, [])
            if direct:
                return direct
            alignment = template_alignment.get(object_id)
            if not isinstance(alignment, dict):
                return []
            return mappings_by_object.get(str(alignment["layout_structure_object_id"]), [])

        reactant_bindings = aligned_bindings(reactants[0]) if len(reactants) == 1 else []
        product_bindings = aligned_bindings(products[0]) if len(products) == 1 else []
        reactant_label = reactant_bindings[0].get("compound_label") if len(reactant_bindings) == 1 else None
        product_label = product_bindings[0].get("compound_label") if len(product_bindings) == 1 else None
        caption = "\n".join(str(value) for value in figures.get(figure_id, {}).get("caption_text", []) if isinstance(value, str))
        caption_semantics = [
            item for item in scope_templates
            if any(isinstance(ref, str) and ref.casefold() in caption.casefold() for ref in item.get("figure_refs", []))
        ]
        # OCR compound labels are useful audit evidence, but they are neither
        # an author of roles nor a veto on an explicit caption/text/table
        # relation.  In particular, ``2n`` may arrive as ``Zn`` and a curved
        # arrow may have no dependable left/right projection.  Once the
        # caption has one scope relation, retain that semantic association and
        # leave label disagreement review-visible downstream instead of
        # erasing the relation here.
        matching_semantics = [
            item for item in caption_semantics
            if isinstance(item.get("source_series"), str) and isinstance(item.get("product_series"), str)
        ]
        if len(physical_arrows) != 1:
            role_status = "ARROW_DIRECTION_UNRESOLVED"
        elif len(reactant_bindings) > 1 or len(product_bindings) > 1:
            role_status = "TEMPLATE_LABEL_UNRESOLVED"
        elif len(matching_semantics) != 1 and scope_templates:
            role_status = "TEMPLATE_SEMANTIC_CONFLICT"
        elif not matching_semantics:
            # A review may only attest to this already-observed template.  It
            # cannot compensate for absent direction evidence, ambiguous
            # bindings, or a semantic conflict in the source artifact.
            review_confirms_sides = bool(review_decision_ids) and bool(reactants) and bool(products) and not set(reactants).intersection(products)
            role_status = "TEMPLATE_ROLE_CONFIRMED" if review_confirms_sides else "TEMPLATE_REVIEW_REQUIRED"
        else:
            role_status = "TEMPLATE_ROLE_CONFIRMED"
        evidence_refs = _unique_strings([
            *reaction.get("evidence_refs", []),
            *[ref for item in physical_arrows for ref in item.get("evidence_refs", [])],
            *[ref for object_id in [*reactants, *products] for ref in template_alignment.get(object_id, {}).get("evidence_refs", [])],
            *[ref for item in reactant_bindings + product_bindings for ref in item.get("evidence_refs", [])],
            *[ref for item in matching_semantics for ref in item.get("evidence_refs", [])],
            *review_decision_ids,
        ])
        records.append({
            "template_id": template_id,
            "figure_id": figure_id,
            "topology_reaction_id": reaction.get("reaction_id"),
            "template_region": figure_layout.get("regions", {}).get("template_region", []),
            "layout_topology_alignment": [
                template_alignment[object_id]
                for object_id in [*reactants, *products]
                if object_id in template_alignment
            ],
            "arrow_candidates": [
                {"arrow_id": item.get("arrow_id"), "direction": item.get("direction"), "status": item.get("status"), "bbox": item.get("bbox")}
                for item in matching_arrows
            ],
            "physical_arrow_ids": [item.get("physical_arrow_id") or item.get("arrow_id") for item in physical_arrows],
            "arrow_direction": direction,
            "reactant_side_object_ids": reactants,
            "product_side_object_ids": products,
            "reactant_label_pattern": reactant_label,
            "product_label_pattern": product_label,
            "direction_evidence": _unique_strings([ref for item in physical_arrows for ref in item.get("evidence_refs", [])]),
            "label_evidence": _unique_strings([ref for item in reactant_bindings + product_bindings for ref in item.get("evidence_refs", [])]),
            "semantic_consistency": (
                "LABEL_OPTIONAL_CONSISTENT" if matching_semantics and (reactant_label is None or product_label is None)
                else "CONSISTENT" if matching_semantics else "USER_REVIEW_CONFIRMED" if review_decision_ids and not scope_templates
                else "UNRESOLVED" if not scope_templates else "CONFLICT"
            ),
            "review_decision_ids": review_decision_ids,
            # These IDs are copied from the current chemical-semantic artifact,
            # after the existing caption/role evidence has established a unique
            # match.  They let the isolated v2 resolver consume explicit
            # membership and condition evidence without reading v1 Scope
            # semantics or matching labels on its own.
            "semantic_scope_template_ids": _unique_strings([
                item.get("scope_relation_template_id") for item in matching_semantics
            ]),
            "condition_template_ids": _unique_strings([
                condition_id
                for item in matching_semantics
                for condition_id in item.get("applicable_conditions", [])
                if isinstance(condition_id, str)
            ]),
            "template_role_status": role_status,
            "evidence_refs": evidence_refs,
        })
    return records


def _caption_audit(layout: dict[str, Any], topology: dict[str, Any]) -> list[dict[str, Any]]:
    """Audit only pre-existing unassociated captions against topology figures."""

    figures = [item for item in topology.get("figures", []) if isinstance(item, dict)]
    records: list[dict[str, Any]] = []
    for page in layout.get("pages", []):
        if not isinstance(page, dict):
            continue
        page_number = page.get("page_number")
        page_figures = [item for item in figures if item.get("page_number") == page_number]
        for caption in page.get("captions", []):
            if not isinstance(caption, dict) or caption.get("association_status") == "MATCHED":
                continue
            content = str(caption.get("content") or "")
            numbers = {item.casefold() for item in re.findall(r"\b(?:figure|scheme|table)\s*([A-Za-z0-9\-]+)", content, flags=re.IGNORECASE)}
            candidates = []
            for figure in page_figures:
                refs = " ".join(str(item) for item in figure.get("figure_refs", []) + figure.get("caption_text", []) if isinstance(item, str)).casefold()
                if numbers and any(token in refs for token in numbers):
                    candidates.append(str(figure.get("figure_id")))
            if len(candidates) == 1:
                status, linked = "CAPTION_LINK_RESOLVED", candidates[0]
            elif not candidates:
                status, linked = "CAPTION_WARNING_NON_BLOCKING", None
            else:
                status, linked = "CAPTION_LINK_UNRESOLVED", None
            records.append({
                "caption_block_id": caption.get("block_id"),
                "page_number": page_number,
                "caption_text": content,
                "caption_bbox": caption.get("bbox"),
                "candidate_figure_ids": candidates,
                "linked_figure_id": linked,
                "status": status,
                "evidence_refs": [f"document-layout-caption:{caption.get('block_id')}"] + [f"figure:{item}" for item in candidates],
            })
    return records


def _scope_direction_inheritance(
    cards: dict[str, dict[str, Any]], templates: list[dict[str, Any]], arrows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Create explicit, non-physical direction inheritance records per ScopeCard."""

    templates_by_figure: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for template in templates:
        if isinstance(template.get("figure_id"), str):
            templates_by_figure[template["figure_id"]].append(template)
    arrows_by_reaction = _template_arrow_index(arrows)
    records: list[dict[str, Any]] = []
    for card_id, card in cards.items():
        figure_id = str(card.get("figure_id") or "")
        candidates = templates_by_figure.get(figure_id, [])
        confirmed = [item for item in candidates if item.get("template_role_status") == "TEMPLATE_ROLE_CONFIRMED"]
        if len(candidates) != 1:
            status, template = "TEMPLATE_MEMBERSHIP_UNRESOLVED", None
        elif len(confirmed) != 1:
            status, template = "DIRECTION_INHERITANCE_BLOCKED", candidates[0]
        else:
            template = confirmed[0]
            reaction_id = str(template.get("topology_reaction_id") or "")
            physical = [item for item in arrows_by_reaction.get(reaction_id, []) if item.get("arrow_status") == "PHYSICAL_ARROW_DIRECTION_CONFIRMED"]
            if len(physical) != 1:
                status = "DIRECTION_INHERITANCE_BLOCKED"
            elif str(card.get("mapping_status")) not in {"INSTANCE_CONFIRMED", "MAPPING_CONFIRMED"}:
                status = "TEMPLATE_MEMBERSHIP_UNRESOLVED"
            elif not isinstance(card.get("structure_object_id"), str):
                status = "TEMPLATE_MEMBERSHIP_UNRESOLVED"
            else:
                status = "TEMPLATE_DIRECTION_INHERITED"
        inherited = [] if template is None else [
            item for item in arrows_by_reaction.get(str(template.get("topology_reaction_id") or ""), [])
            if item.get("arrow_status") == "PHYSICAL_ARROW_DIRECTION_CONFIRMED"
        ]
        records.append({
            "scope_card_id": card_id,
            "figure_id": figure_id,
            "template_id": None if template is None else template.get("template_id"),
            "inherited_arrow_id": (inherited[0].get("physical_arrow_id") or inherited[0].get("arrow_id")) if len(inherited) == 1 else None,
            "inherited_direction": inherited[0].get("direction") if len(inherited) == 1 else None,
            "membership_evidence": _unique_strings([
                *_unique_strings(card.get("evidence_refs")),
                *([] if template is None else _unique_strings(template.get("evidence_refs"))),
            ]),
            "semantic_consistency": None if template is None else template.get("semantic_consistency"),
            "inheritance_status": status,
            "release_to_scope": False,
            "release_to_graph": False,
            "release_to_csv": False,
        })
    return records


_EARLIEST_STAGE = {
    "OCR_TOKEN_UNRESOLVED": "figure_text_lines",
    "RESULT_LINE_SPLIT_UNRESOLVED": "result_line_tokens",
    "STRUCTURE_RESULT_BINDING_UNRESOLVED": "structure_label_mapping",
    "DUPLICATE_LABEL_CONFLICT": "structure_label_mapping",
    "LABEL_ROLE_CONFLICT": "template_role_resolver",
    "TEMPLATE_LABEL_UNRESOLVED": "template_role_resolver",
    "DIRECTION_EVIDENCE_MISSING": "physical_arrow_resolution",
    "CAPTION_LINK_UNRESOLVED": "caption_resolver",
}

_ROOT_CAUSE_TYPE = {
    "DIRECTION_EVIDENCE_MISSING": "PHYSICAL_ARROW_ROOT_CAUSE",
    "OCR_TOKEN_UNRESOLVED": "OCR_TOKEN_ROOT_CAUSE",
    "RESULT_LINE_SPLIT_UNRESOLVED": "RESULT_LINE_SPLIT_ROOT_CAUSE",
    "STRUCTURE_RESULT_BINDING_UNRESOLVED": "STRUCTURE_RESULT_BINDING_ROOT_CAUSE",
    "DUPLICATE_LABEL_CONFLICT": "DUPLICATE_LABEL_ROOT_CAUSE",
    "TEMPLATE_LABEL_UNRESOLVED": "TEMPLATE_MEMBERSHIP_ROOT_CAUSE",
    "LABEL_ROLE_CONFLICT": "TEMPLATE_MEMBERSHIP_ROOT_CAUSE",
}


def _root_cause_groups(unresolved: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Coalesce derived failures without removing the original audit records."""

    buckets: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for item in unresolved:
        category = str(item.get("failure_category") or "OCR_TOKEN_UNRESOLVED")
        root_type = _ROOT_CAUSE_TYPE.get(category, category)
        anchor = str(item.get("scope_card_id") or item.get("figure_id") or item.get("object_id") or "unscoped")
        action = str(item.get("required_next_action") or "EVIDENCE_REVIEW")
        buckets[(root_type, anchor, action)].append(item)
    groups: list[dict[str, Any]] = []
    for (root_type, anchor, action), members in sorted(buckets.items()):
        scope_card_ids = sorted({str(item["scope_card_id"]) for item in members if isinstance(item.get("scope_card_id"), str)})
        template_ids = sorted({str(item["object_id"]) for item in members if str(item.get("source")) == "template_role_resolver"})
        refs = _unique_strings([ref for item in members for ref in item.get("evidence_refs", [])])
        group_id = f"root-cause-{sha256_value({'category': root_type, 'anchor': anchor, 'members': sorted(str(item['object_id']) for item in members)})[:16]}"
        groups.append({
            "root_cause_group_id": group_id,
            "root_cause_type": root_type,
            "affected_scope_card_ids": scope_card_ids,
            "affected_template_ids": template_ids,
            "dependent_unresolved_object_ids": sorted({str(item["object_id"]) for item in members}),
            "earliest_failure_stage": _EARLIEST_STAGE.get(str(members[0].get("failure_category")), "topology_fusion"),
            "required_resolution_action": action,
            "evidence_refs": refs,
        })
    return groups


def _topology_dependency_graph(groups: list[dict[str, Any]], unresolved: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    nodes = [
        {"node_id": group["root_cause_group_id"], "node_type": "ROOT_CAUSE_GROUP", "status": "REVIEW_REQUIRED"}
        for group in groups
    ]
    nodes.extend({"node_id": str(item["object_id"]), "node_type": "UNRESOLVED_OBJECT", "status": item["failure_category"]} for item in unresolved)
    edges: list[dict[str, Any]] = []
    for group in groups:
        for object_id in group["dependent_unresolved_object_ids"]:
            edges.append({"from_node_id": group["root_cause_group_id"], "to_node_id": object_id, "relation": "ROOT_CAUSE_OF"})
    return nodes, edges


def _review_items(
    unresolved: list[dict[str, Any]], cards: dict[str, dict[str, Any]], lines: dict[str, dict[str, Any]],
    tokens: dict[str, list[dict[str, Any]]], figures: dict[str, dict[str, Any]], templates: dict[str, list[dict[str, Any]]],
    semantic_templates: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for item in unresolved:
        figure_id = item.get("figure_id")
        if not isinstance(figure_id, str):
            continue
        card = cards.get(str(item.get("scope_card_id")))
        line = lines.get(str(card.get("result_line_id"))) if isinstance(card, dict) else None
        figure = figures.get(figure_id, {})
        result.append({
            "review_item_id": f"topology-review-{sha256_value({'object': item['object_id'], 'category': item['failure_category']})[:16]}",
            "object_id": item["object_id"],
            "figure_id": figure_id,
            "failure_category": item["failure_category"],
            "original_figure": {"path": figure.get("image_path"), "sha256": figure.get("image_sha256"), "page_number": figure.get("page_number")},
            "structure_or_context_reference": None if not isinstance(card, dict) else {"structure_bbox": card.get("structure_region"), "context_bbox": card.get("card_region"), "structure_object_id": card.get("structure_object_id")},
            "result_line": None if not isinstance(card, dict) else {"result_line_id": card.get("result_line_id"), "bbox": card.get("result_line_region"), "text": line.get("raw_text") if isinstance(line, dict) else None},
            "result_line_tokens": tokens.get(str(card.get("result_line_id")), []) if isinstance(card, dict) else [],
            "neighboring_scope_card_ids": [] if not isinstance(card, dict) else [other_id for other_id, other in cards.items() if other_id != card.get("scope_card_id") and other.get("figure_id") == figure_id and (other.get("row_id") == card.get("row_id") or other.get("column_id") == card.get("column_id"))],
            "current_label_candidates": item["current_candidates"],
            "current_structure_binding_candidates": item["competing_candidates"],
            "template_candidates": templates.get(figure_id, []),
            "text_series_relations": [
                {"template_id": value.get("template_id") or value.get("scope_relation_id"), "source_series": value.get("source_series"), "product_series": value.get("product_series"), "figure_refs": value.get("figure_refs", []), "evidence_refs": value.get("evidence_refs", [])}
                for value in semantic_templates if isinstance(value, dict)
            ],
            "provenance": item["evidence_refs"],
            "allowed_ai_actions": _REVIEW_ACTIONS,
            "review_status": "REVIEW_REQUIRED",
            "release_to_scope": False,
            "release_to_graph": False,
            "release_to_csv": False,
        })
    for packet in result:
        packet["allowed_candidate_ids"] = sorted(_candidate_identifiers(packet))
    return result


def _root_review_items(
    groups: list[dict[str, Any]], unresolved: list[dict[str, Any]], cards: dict[str, dict[str, Any]],
    lines: dict[str, dict[str, Any]], tokens: dict[str, list[dict[str, Any]]], figures: dict[str, dict[str, Any]],
    templates: dict[str, list[dict[str, Any]]], semantic_templates: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Make one targeted packet per root cause, never per already-confirmed item."""

    by_object = {str(item["object_id"]): item for item in unresolved}
    selected: list[dict[str, Any]] = []
    group_for_object: dict[str, dict[str, Any]] = {}
    for group in groups:
        members = [by_object[item] for item in group["dependent_unresolved_object_ids"] if item in by_object]
        if members:
            selected.append(members[0])
            group_for_object[str(members[0]["object_id"])] = group
    packets = _review_items(selected, cards, lines, tokens, figures, templates, semantic_templates)
    for packet in packets:
        group = group_for_object[packet["object_id"]]
        packet["review_item_id"] = f"topology-review-{group['root_cause_group_id']}"
        packet["root_cause_group_id"] = group["root_cause_group_id"]
        packet["dependent_unresolved_object_ids"] = group["dependent_unresolved_object_ids"]
        packet["review_evidence_sha256"] = sha256_value({key: value for key, value in packet.items() if key != "review_evidence_sha256"})
    return packets


def _candidate_identifiers(value: object) -> set[str]:
    """Return only existing IDs appearing in a review packet; never invent one."""

    identifiers: set[str] = set()
    id_keys = {"arrow_id", "physical_arrow_id", "candidate_id", "template_id", "structure_object_id", "figure_object_id", "label_id", "token_id", "line_id", "result_line_id", "scope_card_id", "object_id"}
    if isinstance(value, dict):
        for key, item in value.items():
            if key in id_keys and isinstance(item, str):
                identifiers.add(item)
            identifiers.update(_candidate_identifiers(item))
    elif isinstance(value, list):
        for item in value:
            identifiers.update(_candidate_identifiers(item))
    return identifiers


def _review_queue_sha256(document_id: str, review_items: list[dict[str, Any]]) -> str:
    """Fingerprint review evidence without making the embedded queue hash recursive."""

    canonical_items = [
        {key: value for key, value in item.items() if key != "review_queue_sha256"}
        for item in review_items
    ]
    return sha256_value({"document_id": document_id, "review_items": canonical_items})


def _review_decision_audit(path: Path | None, document_id: str, review_items: list[dict[str, Any]]) -> tuple[dict[str, Any], str | None]:
    """Validate optional AI/human choices as bounded fusion inputs.

    Decisions only attest to a candidate already present in the packet.  They
    cannot change a mapping, create a geometric object, or assert a release.
    """

    queue_sha = _review_queue_sha256(document_id, review_items)
    audit: dict[str, Any] = {
        "document_id": document_id,
        "review_queue_sha256": queue_sha,
        "decision_status": "NOT_PROVIDED",
        "accepted_decisions": [],
        "rejected_decisions": [],
        "release_to_scope": False,
        "release_to_graph": False,
        "release_to_csv": False,
    }
    if path is None:
        return audit, None
    raw = load_json(path)
    if not isinstance(raw, dict) or raw.get("schema_name") != TOPOLOGY_REVIEW_DECISIONS_SCHEMA_NAME:
        audit["decision_status"] = "INVALID_ENVELOPE"
        audit["rejected_decisions"].append({"reason": "TOPOLOGY_REVIEW_DECISIONS_SCHEMA_MISMATCH"})
        return audit, sha256_file(path)
    validate_artifact(raw, TOPOLOGY_REVIEW_DECISIONS_SCHEMA)
    payload = raw.get("payload")
    input_fingerprints = raw.get("input_fingerprints")
    if (
        not isinstance(payload, dict) or raw.get("data") != payload or payload.get("document_id") != document_id
        or payload.get("review_queue_sha256") != queue_sha or not isinstance(input_fingerprints, dict)
        or input_fingerprints.get("review_queue_sha256") != queue_sha
    ):
        audit["decision_status"] = "STALE_OR_FOREIGN_QUEUE"
        audit["rejected_decisions"].append({"reason": "REVIEW_QUEUE_HASH_MISMATCH"})
        return audit, sha256_file(path)
    packets = {str(item["review_item_id"]): item for item in review_items}
    allowed_fields = {"review_item_id", "review_item_evidence_sha256", "action", "selected_candidate_id", "rejected_candidate_ids", "conclusion"}
    for decision in payload.get("decisions", []):
        if not isinstance(decision, dict):
            audit["rejected_decisions"].append({"reason": "DECISION_NOT_OBJECT"}); continue
        review_id = decision.get("review_item_id")
        packet = packets.get(str(review_id))
        out_of_scope_field = next((key for key in decision if key not in allowed_fields), None)
        if packet is None or out_of_scope_field is not None:
            audit["rejected_decisions"].append({"review_item_id": review_id, "reason": "REVIEW_DECISION_OUT_OF_SCOPE", "details": "unknown review item" if packet is None else f"unpermitted field:{out_of_scope_field}"}); continue
        if decision.get("review_item_evidence_sha256") != packet.get("review_evidence_sha256"):
            audit["rejected_decisions"].append({"review_item_id": review_id, "reason": "REVIEW_EVIDENCE_FINGERPRINT_MISMATCH"}); continue
        action = decision.get("action")
        selected = decision.get("selected_candidate_id")
        if action not in packet["allowed_ai_actions"]:
            audit["rejected_decisions"].append({"review_item_id": review_id, "reason": "ACTION_NOT_ALLOWED"}); continue
        allowed_ids = set(packet.get("allowed_candidate_ids", _candidate_identifiers(packet)))
        rejected = decision.get("rejected_candidate_ids", [])
        if not isinstance(rejected, list) or any(not isinstance(item, str) or item not in allowed_ids for item in rejected):
            audit["rejected_decisions"].append({"review_item_id": review_id, "reason": "REVIEW_DECISION_OUT_OF_SCOPE", "details": "rejected candidate outside review packet"}); continue
        if selected is not None and (not isinstance(selected, str) or selected not in allowed_ids):
            audit["rejected_decisions"].append({"review_item_id": review_id, "reason": "REVIEW_DECISION_OUT_OF_SCOPE", "details": "selected candidate outside review packet"}); continue
        audit["accepted_decisions"].append({"review_item_id": review_id, "action": action, "selected_candidate_id": selected, "rejected_candidate_ids": rejected, "conclusion": decision.get("conclusion")})
    audit["decision_status"] = "VALIDATED" if not audit["rejected_decisions"] else "PARTIALLY_VALIDATED"
    return audit, sha256_file(path)


class TopologyResumeResolver(BaseModule):
    stage_id = "topology_resume"
    schema_name = TOPOLOGY_RESUME_REPORT_SCHEMA_NAME
    output_schema = TOPOLOGY_RESUME_REPORT_SCHEMA
    public_artifact_filename = "topology_resume_report.json"

    def __init__(self, settings: TopologyResumeSettings) -> None:
        self.settings = settings

    def empty_data(self) -> dict[str, Any]:
        return {
            "document_id": "unavailable", "resume_status": "FAILED", "input_artifacts": {}, "input_validation": {},
            "unresolved_object_count": 0, "targeted_review_count": 0, "template_role_status_summary": {},
            "caption_status_summary": {}, "physical_arrow_status_summary": {}, "direction_inheritance_status_summary": {},
            "root_cause_group_count": 0, "review_decision_status": "NOT_PROVIDED", "topology_fusion_status": "TOPOLOGY_REVIEW_REQUIRED",
            "release_to_scope": False, "release_to_graph": False, "release_to_csv": False, "false_release_count": 0, "outputs": {},
        }

    def _write_sidecar(self, *, context: Any, filename: str, schema_name: str, schema: dict[str, Any], data: dict[str, Any], status: ModuleStatus, input_fingerprints: dict[str, str]) -> Path:
        destination = context.artifact_dir / self.stage_id / filename
        artifact = make_artifact(
            schema_name=schema_name, run_id=context.run_id, stage_id=self.stage_id, status=status, data=data,
            producer_module=self.stage_id, producer_version=RESOLVER_VERSION, input_fingerprints=input_fingerprints,
            config_fingerprints={"config_sha256": sha256_value(context.config)}, model_weight_sha256={},
        )
        validate_artifact(artifact, schema)
        atomic_write_json(destination, artifact)
        return destination

    def execute(self, context: Any, inputs: dict[str, dict[str, Any]]) -> ModuleExecution:
        del inputs
        settings = self.settings
        verified = {
            "document_layout": _load_verified(settings.document_layout_path, "chem_workflow.document_layout", "document_parser"),
            "chemical_semantics": _load_verified(settings.chemical_semantics_path, "chem_workflow.chemical_semantics", "semantic_parser"),
            "reaction_topology": _load_verified(settings.reaction_topology_path, "chem_workflow.reaction_topology", "topology_parser"),
            "figure_labels": _load_verified(settings.figure_labels_path, "chem_workflow.figure_labels", "figure_labels"),
            "figure_label_resolution_report": _load_verified(settings.figure_label_resolution_report_path, "chem_workflow.label_resolution_report", "figure_labels"),
            "scope_cards": _load_verified(settings.scope_cards_path, "chem_workflow.scope_cards", "figure_labels"),
            "structure_label_mapping": _load_verified(settings.structure_label_mapping_path, "chem_workflow.structure_label_mapping", "figure_labels"),
            "scope_semantics": _load_verified(settings.scope_semantics_path, "chem_workflow.scope_semantics", "scope_semantic_resolver"),
        }
        data = {name: record.data for name, record in verified.items()}
        document_ids = {str(value.get("document_id")) for value in data.values() if isinstance(value.get("document_id"), str)}
        if len(document_ids) != 1:
            raise ValueError(f"TOPOLOGY_RESUME_DOCUMENT_ID_MISMATCH: {sorted(document_ids)}")
        document_id = next(iter(document_ids))
        topology_figure_ids = {str(item.get("figure_id")) for item in data["reaction_topology"].get("figures", []) if isinstance(item, dict)}
        for source in ("figure_labels", "scope_cards", "structure_label_mapping", "scope_semantics"):
            for item in data[source].get("unresolved_objects", []):
                if isinstance(item, dict) and isinstance(item.get("figure_id"), str) and item["figure_id"] not in topology_figure_ids:
                    raise ValueError(f"TOPOLOGY_RESUME_FIGURE_ID_MISMATCH in {source}: {item['figure_id']}")

        label_paths = data["figure_labels"]
        linked_lines = _linked_artifact(_path_or_none(label_paths.get("figure_text_lines_path")), "chem_workflow.figure_text_lines")
        linked_tokens = _linked_artifact(_path_or_none(label_paths.get("result_line_tokens_path")), "chem_workflow.result_line_tokens")
        linked_layout = _linked_artifact(_path_or_none(label_paths.get("figure_layout_path")), "chem_workflow.figure_layout")
        if linked_lines is not None: verified["figure_text_lines"] = linked_lines
        if linked_tokens is not None: verified["result_line_tokens"] = linked_tokens
        if linked_layout is not None: verified["figure_layout"] = linked_layout
        lines_data = linked_lines.data if linked_lines is not None else {}
        tokens_data = linked_tokens.data if linked_tokens is not None else {}
        layout_data = linked_layout.data if linked_layout is not None else {"figures": []}
        lines = {str(item.get("line_id") or item.get("text_line_id")): item for item in lines_data.get("lines", []) if isinstance(item, dict)}
        tokens: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for item in tokens_data.get("tokens", []):
            if isinstance(item, dict) and isinstance(item.get("parent_line_id"), str):
                tokens[item["parent_line_id"]].append(item)
        cards = {str(item.get("scope_card_id")): item for item in data["scope_cards"].get("cards", []) if isinstance(item, dict)}
        figures = {str(item.get("figure_id")): item for item in data["reaction_topology"].get("figures", []) if isinstance(item, dict)}

        unresolved: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        def add(row: dict[str, Any], source: str, **kwargs: Any) -> None:
            item = _unresolved_row(row, source=source, **kwargs)
            key = (item["object_id"], item["failure_category"])
            if key not in seen:
                unresolved.append(item); seen.add(key)
        for source in ("figure_labels", "structure_label_mapping"):
            for row in data[source].get("unresolved_objects", []):
                if isinstance(row, dict): add(row, source)
        for card in cards.values():
            if str(card.get("mapping_status")) not in {"INSTANCE_CONFIRMED", "MAPPING_CONFIRMED"}:
                add(card, "scope_cards", scope_card_id=str(card.get("scope_card_id")))

        # The first pass gives the evidence builder stable template IDs.  It is
        # deliberately not a release decision and consumes no new model/OCR
        # output.
        provisional_templates = _template_role_resolution(
            data["reaction_topology"], layout_data, data["structure_label_mapping"], data["chemical_semantics"],
        )
        arrow_builder = PhysicalArrowEvidenceBuilder(
            topology=data["reaction_topology"], document_layout=data["document_layout"], template_records=provisional_templates,
        )
        arrow_evidence = arrow_builder.build()
        physical_arrow_records = arrow_evidence["arrows"]
        template_records = _template_role_resolution(
            data["reaction_topology"], layout_data, data["structure_label_mapping"], data["chemical_semantics"], physical_arrow_records,
        )
        candidates_by_template: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for candidate in arrow_evidence["candidates"]:
            for template_id in candidate.get("candidate_template_ids", []):
                if isinstance(template_id, str):
                    candidates_by_template[template_id].append(candidate)
        for template in template_records:
            template["physical_arrow_candidates"] = candidates_by_template.get(str(template.get("template_id")), [])
        for record in template_records:
            status = record["template_role_status"]
            if status == "TEMPLATE_ROLE_CONFIRMED":
                continue
            category = {
                "TEMPLATE_LABEL_UNRESOLVED": "TEMPLATE_LABEL_UNRESOLVED",
                "ARROW_DIRECTION_UNRESOLVED": "DIRECTION_EVIDENCE_MISSING",
                "TEMPLATE_SEMANTIC_CONFLICT": "LABEL_ROLE_CONFLICT",
            }.get(status, "TEMPLATE_LABEL_UNRESOLVED")
            add({"object_id": record["template_id"], "figure_id": record["figure_id"], "current_candidates": [record], "evidence_refs": record["evidence_refs"], "status": status, "reason": status}, "template_role_resolver", category=category, next_action="REVIEW_TEMPLATE_ROLE_AND_DIRECTION")

        caption_records = _caption_audit(data["document_layout"], data["reaction_topology"])
        for record in caption_records:
            if record["status"] == "CAPTION_LINK_UNRESOLVED":
                add({"object_id": record["caption_block_id"], "figure_id": None, "current_candidates": record["candidate_figure_ids"], "evidence_refs": record["evidence_refs"], "status": record["status"], "reason": record["status"]}, "caption_resolver", category="CAPTION_LINK_UNRESOLVED", next_action="CAPTION_RESOLUTION")

        templates_by_figure: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for record in template_records: templates_by_figure[str(record["figure_id"])].append(record)
        direction_inheritances = _scope_direction_inheritance(cards, template_records, physical_arrow_records)
        # Inheritance failures are derivatives of an already-recorded template
        # direction or ScopeCard binding failure.  Keep their card-level audit
        # records, but do not multiply a single root cause into dozens of new
        # visual-review requests.
        root_causes = _root_cause_groups(unresolved)
        review_items = _root_review_items(
            root_causes, unresolved, cards, lines, tokens, figures, templates_by_figure,
            [item for item in data["chemical_semantics"].get("scope_relation_templates", []) if isinstance(item, dict)],
        )
        # A reviewer must be able to prove exactly which immutable artifacts
        # and candidate set were inspected.  The per-packet evidence hash is
        # recalculated after these provenance bindings are attached.
        review_input_artifact_sha256s = {name: record.source_sha256 for name, record in verified.items()}
        for packet in review_items:
            packet["input_artifact_sha256s"] = review_input_artifact_sha256s
            packet["review_evidence_sha256"] = sha256_value({
                key: value for key, value in packet.items()
                if key not in {"review_evidence_sha256", "review_queue_sha256"}
            })
        decision_audit, review_decision_sha = _review_decision_audit(settings.review_decisions_path, document_id, review_items)
        for packet in review_items:
            packet["review_queue_sha256"] = decision_audit["review_queue_sha256"]
        selected_arrow_candidates = {
            str(item["selected_candidate_id"])
            for item in decision_audit["accepted_decisions"]
            if item.get("action") in {"ARROWHEAD_DIRECTION_SELECTED", "TEMPLATE_ASSOCIATION_SELECTED", "ASSESS_ARROW_DIRECTION"}
            and isinstance(item.get("selected_candidate_id"), str)
        }
        review_packets_by_id = {str(packet.get("review_item_id")): packet for packet in review_items}
        reviewed_template_decision_ids: dict[str, list[str]] = defaultdict(list)
        for decision in decision_audit["accepted_decisions"]:
            selected = decision.get("selected_candidate_id")
            packet = review_packets_by_id.get(str(decision.get("review_item_id")))
            if (
                decision.get("action") == "TEMPLATE_ASSOCIATION_SELECTED" and isinstance(selected, str)
                and isinstance(packet, dict) and packet.get("object_id") == selected
            ):
                reviewed_template_decision_ids[selected].append(str(decision["review_item_id"]))
        pre_review_refusion = {
            "physical_arrow_status_summary": arrow_status_summary(physical_arrow_records, "arrow_status"),
            "template_role_status_summary": dict(Counter(str(item["template_role_status"]) for item in template_records)),
            "unresolved_object_count": len(unresolved),
        }
        if selected_arrow_candidates:
            # A decision may select only a fully observed candidate already in
            # the immutable evidence table.  Rebuild and refusion therefore
            # remains deterministic; the decision itself never authors a path.
            arrow_evidence = arrow_builder.build(selected_arrow_candidates)
            physical_arrow_records = arrow_evidence["arrows"]
            template_records = _template_role_resolution(
                data["reaction_topology"], layout_data, data["structure_label_mapping"], data["chemical_semantics"], physical_arrow_records,
                reviewed_template_decision_ids,
            )
            candidates_by_template = defaultdict(list)
            for candidate in arrow_evidence["candidates"]:
                for template_id in candidate.get("candidate_template_ids", []):
                    if isinstance(template_id, str):
                        candidates_by_template[template_id].append(candidate)
            for template in template_records:
                template["physical_arrow_candidates"] = candidates_by_template.get(str(template.get("template_id")), [])
            # Replace only the derived template-direction rows.  OCR/card/
            # caption evidence remains untouched and independently auditable.
            unresolved = [item for item in unresolved if item.get("source") != "template_role_resolver"]
            seen = {(item["object_id"], item["failure_category"]) for item in unresolved}
            for record in template_records:
                status = record["template_role_status"]
                if status == "TEMPLATE_ROLE_CONFIRMED":
                    continue
                category = {
                    "TEMPLATE_LABEL_UNRESOLVED": "TEMPLATE_LABEL_UNRESOLVED",
                    "ARROW_DIRECTION_UNRESOLVED": "DIRECTION_EVIDENCE_MISSING",
                    "TEMPLATE_SEMANTIC_CONFLICT": "LABEL_ROLE_CONFLICT",
                }.get(status, "TEMPLATE_LABEL_UNRESOLVED")
                add({"object_id": record["template_id"], "figure_id": record["figure_id"], "current_candidates": [record], "evidence_refs": record["evidence_refs"], "status": status, "reason": status}, "template_role_resolver", category=category, next_action="REVIEW_TEMPLATE_ROLE_AND_DIRECTION")
            templates_by_figure = defaultdict(list)
            for record in template_records:
                templates_by_figure[str(record["figure_id"])].append(record)
            direction_inheritances = _scope_direction_inheritance(cards, template_records, physical_arrow_records)
            root_causes = _root_cause_groups(unresolved)
            review_items = _root_review_items(
                root_causes, unresolved, cards, lines, tokens, figures, templates_by_figure,
                [item for item in data["chemical_semantics"].get("scope_relation_templates", []) if isinstance(item, dict)],
            )
            for packet in review_items:
                packet["input_artifact_sha256s"] = review_input_artifact_sha256s
                packet["review_evidence_sha256"] = sha256_value({
                    key: value for key, value in packet.items()
                    if key not in {"review_evidence_sha256", "review_queue_sha256"}
                })
            post_refusion_queue_sha = _review_queue_sha256(document_id, review_items)
            for packet in review_items:
                packet["review_queue_sha256"] = post_refusion_queue_sha
        dependency_nodes, dependency_edges = _topology_dependency_graph(root_causes, unresolved)
        template_statuses = Counter(str(item["template_role_status"]) for item in template_records)
        caption_statuses = Counter(str(item["status"]) for item in caption_records)
        arrow_statuses = Counter(str(item["arrow_status"]) for item in physical_arrow_records)
        inheritance_statuses = Counter(str(item["inheritance_status"]) for item in direction_inheritances)

        mapping_rows = [item for item in data["structure_label_mapping"].get("mappings", []) if isinstance(item, dict)]
        confirmed_mappings = [item for item in mapping_rows if item.get("mapping_status") == "MAPPING_CONFIRMED" and item.get("uniqueness_status") == "UNIQUE"]
        unique_label_ids = [str(item.get("label_id")) for item in confirmed_mappings if isinstance(item.get("label_id"), str)]
        unique_object_ids = [str(item.get("structure_object_id")) for item in confirmed_mappings if isinstance(item.get("structure_object_id"), str)]
        duplicate_rois = len(unique_label_ids) != len(set(unique_label_ids))
        duplicate_objects = len(unique_object_ids) != len(set(unique_object_ids))
        all_cards_confirmed = bool(cards) and all(card.get("mapping_status") == "INSTANCE_CONFIRMED" for card in cards.values())
        all_templates_confirmed = bool(template_records) and all(item["template_role_status"] == "TEMPLATE_ROLE_CONFIRMED" for item in template_records)
        all_inheritances_confirmed = bool(direction_inheritances) and all(item["inheritance_status"] == "TEMPLATE_DIRECTION_INHERITED" for item in direction_inheritances)
        physical_arrow_evidence_complete = bool(physical_arrow_records) and all(item["arrow_status"] == "PHYSICAL_ARROW_DIRECTION_CONFIRMED" for item in physical_arrow_records)
        review_decisions_valid = decision_audit["decision_status"] in {"NOT_PROVIDED", "VALIDATED"}
        confirmed = (
            not unresolved and not duplicate_rois and not duplicate_objects and all_cards_confirmed
            and all_templates_confirmed and all_inheritances_confirmed and physical_arrow_evidence_complete and review_decisions_valid
        )
        fusion_status = "TOPOLOGY_CONFIRMED" if confirmed else "TOPOLOGY_REVIEW_REQUIRED"
        fusion_data = {
            "document_id": document_id, "topology_fusion_status": fusion_status,
            "hard_constraint_results": {
                "unique_formal_labels": not duplicate_rois, "unique_structure_bindings": not duplicate_objects,
                "template_and_instance_separated": True, "direction_evidence_complete": all_templates_confirmed,
                "scope_direction_inheritance_complete": all_inheritances_confirmed,
                "physical_arrow_evidence_complete": physical_arrow_evidence_complete,
                "review_decisions_validated": review_decisions_valid,
                "unresolved_object_count": len(unresolved), "competing_candidates_preserved": True,
            },
            "unresolved_object_count": len(unresolved), "release_to_scope": confirmed, "release_to_graph": False,
            "release_to_csv": False, "false_release_count": 0,
        }
        output_status = ModuleStatus.SUCCESS if confirmed else ModuleStatus.REVIEW_REQUIRED
        input_fingerprints = {name: record.source_sha256 for name, record in verified.items()}
        if review_decision_sha is not None:
            input_fingerprints["topology_review_decisions"] = review_decision_sha
        destination = context.artifact_dir / self.stage_id
        paths = {
            "topology_unresolved_objects": self._write_sidecar(context=context, filename="topology_unresolved_objects.json", schema_name=TOPOLOGY_UNRESOLVED_OBJECTS_SCHEMA_NAME, schema=TOPOLOGY_UNRESOLVED_OBJECTS_SCHEMA, data={"document_id": document_id, "objects": unresolved, "category_counts": dict(Counter(item["failure_category"] for item in unresolved)), "release_to_scope": False, "release_to_graph": False, "release_to_csv": False}, status=output_status, input_fingerprints=input_fingerprints),
            "topology_targeted_review_queue": self._write_sidecar(context=context, filename="topology_targeted_review_queue.json", schema_name=TOPOLOGY_TARGETED_REVIEW_QUEUE_SCHEMA_NAME, schema=TOPOLOGY_TARGETED_REVIEW_QUEUE_SCHEMA, data={"document_id": document_id, "review_items": review_items, "allowed_ai_actions": _REVIEW_ACTIONS, "release_to_scope": False, "release_to_graph": False, "release_to_csv": False}, status=output_status, input_fingerprints=input_fingerprints),
            "template_role_resolution": self._write_sidecar(context=context, filename="template_role_resolution.json", schema_name=TEMPLATE_ROLE_RESOLUTION_SCHEMA_NAME, schema=TEMPLATE_ROLE_RESOLUTION_SCHEMA, data={"document_id": document_id, "templates": template_records, "status_summary": dict(template_statuses), "release_to_scope": False, "release_to_graph": False, "release_to_csv": False}, status=output_status, input_fingerprints=input_fingerprints),
            "caption_binding_audit": self._write_sidecar(context=context, filename="caption_binding_audit.json", schema_name=CAPTION_BINDING_AUDIT_SCHEMA_NAME, schema=CAPTION_BINDING_AUDIT_SCHEMA, data={"document_id": document_id, "caption_records": caption_records, "status_summary": dict(caption_statuses), "release_to_scope": False, "release_to_graph": False, "release_to_csv": False}, status=output_status, input_fingerprints=input_fingerprints),
            "topology_fusion_report": self._write_sidecar(context=context, filename="topology_fusion_report.json", schema_name=TOPOLOGY_FUSION_REPORT_SCHEMA_NAME, schema=TOPOLOGY_FUSION_REPORT_SCHEMA, data=fusion_data, status=output_status, input_fingerprints=input_fingerprints),
        }
        caption_data = {"document_id": document_id, "caption_records": caption_records, "status_summary": dict(caption_statuses), "release_to_scope": False, "release_to_graph": False, "release_to_csv": False}
        paths.update({
            "caption_bindings": self._write_sidecar(context=context, filename="caption_bindings.json", schema_name=CAPTION_BINDINGS_SCHEMA_NAME, schema=CAPTION_BINDINGS_SCHEMA, data=caption_data, status=output_status, input_fingerprints=input_fingerprints),
            "physical_arrow_clusters": self._write_sidecar(context=context, filename="physical_arrow_clusters.json", schema_name=PHYSICAL_ARROW_CLUSTERS_SCHEMA_NAME, schema=PHYSICAL_ARROW_CLUSTERS_SCHEMA, data={"document_id": document_id, "clusters": arrow_evidence["clusters"], "status_summary": {"CLUSTER_COUNT": len(arrow_evidence["clusters"])}, "release_to_scope": False, "release_to_graph": False, "release_to_csv": False}, status=output_status, input_fingerprints=input_fingerprints),
            "template_arrow_requirements": self._write_sidecar(context=context, filename="template_arrow_requirements.json", schema_name=TEMPLATE_ARROW_REQUIREMENTS_SCHEMA_NAME, schema=TEMPLATE_ARROW_REQUIREMENTS_SCHEMA, data={"document_id": document_id, "requirements": arrow_evidence["requirements"], "status_summary": dict(Counter(str(item.get("requirement_status")) for item in arrow_evidence["requirements"])), "release_to_scope": False, "release_to_graph": False, "release_to_csv": False}, status=output_status, input_fingerprints=input_fingerprints),
            "physical_arrow_candidates": self._write_sidecar(context=context, filename="physical_arrow_candidates.json", schema_name=PHYSICAL_ARROW_CANDIDATES_SCHEMA_NAME, schema=PHYSICAL_ARROW_CANDIDATES_SCHEMA, data={"document_id": document_id, "candidates": arrow_evidence["candidates"], "status_summary": dict(Counter(str(item.get("candidate_status")) for item in arrow_evidence["candidates"])), "release_to_scope": False, "release_to_graph": False, "release_to_csv": False}, status=output_status, input_fingerprints=input_fingerprints),
            "refined_arrow_shafts": self._write_sidecar(context=context, filename="refined_arrow_shafts.json", schema_name=REFINED_ARROW_SHAFTS_SCHEMA_NAME, schema=REFINED_ARROW_SHAFTS_SCHEMA, data={"document_id": document_id, "shafts": arrow_evidence["refined_shafts"], "status_summary": dict(Counter(str(item.get("refinement_status")) for item in arrow_evidence["refined_shafts"])), "release_to_scope": False, "release_to_graph": False, "release_to_csv": False}, status=output_status, input_fingerprints=input_fingerprints),
            "clustered_arrowhead_candidates": self._write_sidecar(context=context, filename="clustered_arrowhead_candidates.json", schema_name=CLUSTERED_ARROWHEAD_CANDIDATES_SCHEMA_NAME, schema=CLUSTERED_ARROWHEAD_CANDIDATES_SCHEMA, data={"document_id": document_id, "arrowhead_clusters": arrow_evidence["arrowhead_clusters"], "status_summary": dict(Counter(str(item.get("cluster_status")) for item in arrow_evidence["arrowhead_clusters"])), "release_to_scope": False, "release_to_graph": False, "release_to_csv": False}, status=output_status, input_fingerprints=input_fingerprints),
            "shaft_head_associations": self._write_sidecar(context=context, filename="shaft_head_associations.json", schema_name=SHAFT_HEAD_ASSOCIATIONS_SCHEMA_NAME, schema=SHAFT_HEAD_ASSOCIATIONS_SCHEMA, data={"document_id": document_id, "associations": arrow_evidence["associations"], "status_summary": dict(Counter(str(item.get("resolution_status")) for item in arrow_evidence["associations"])), "release_to_scope": False, "release_to_graph": False, "release_to_csv": False}, status=output_status, input_fingerprints=input_fingerprints),
            "physical_arrow_resolution": self._write_sidecar(context=context, filename="physical_arrow_resolution.json", schema_name=PHYSICAL_ARROW_RESOLUTION_SCHEMA_NAME, schema=PHYSICAL_ARROW_RESOLUTION_SCHEMA, data={"document_id": document_id, "arrows": physical_arrow_records, "status_summary": dict(arrow_statuses), "release_to_scope": False, "release_to_graph": False, "release_to_csv": False}, status=output_status, input_fingerprints=input_fingerprints),
            "scope_direction_inheritance": self._write_sidecar(context=context, filename="scope_direction_inheritance.json", schema_name=SCOPE_DIRECTION_INHERITANCE_SCHEMA_NAME, schema=SCOPE_DIRECTION_INHERITANCE_SCHEMA, data={"document_id": document_id, "inheritances": direction_inheritances, "status_summary": dict(inheritance_statuses), "release_to_scope": False, "release_to_graph": False, "release_to_csv": False}, status=output_status, input_fingerprints=input_fingerprints),
            "topology_root_causes": self._write_sidecar(context=context, filename="topology_root_causes.json", schema_name=TOPOLOGY_ROOT_CAUSES_SCHEMA_NAME, schema=TOPOLOGY_ROOT_CAUSES_SCHEMA, data={"document_id": document_id, "root_cause_groups": root_causes, "status_summary": dict(Counter(item["root_cause_type"] for item in root_causes)), "release_to_scope": False, "release_to_graph": False, "release_to_csv": False}, status=output_status, input_fingerprints=input_fingerprints),
            "topology_dependency_graph": self._write_sidecar(context=context, filename="topology_dependency_graph.json", schema_name=TOPOLOGY_DEPENDENCY_GRAPH_SCHEMA_NAME, schema=TOPOLOGY_DEPENDENCY_GRAPH_SCHEMA, data={"document_id": document_id, "nodes": dependency_nodes, "edges": dependency_edges, "release_to_scope": False, "release_to_graph": False, "release_to_csv": False}, status=output_status, input_fingerprints=input_fingerprints),
            "topology_review_decision_audit": self._write_sidecar(context=context, filename="topology_review_decision_audit.json", schema_name=TOPOLOGY_REVIEW_DECISION_AUDIT_SCHEMA_NAME, schema=TOPOLOGY_REVIEW_DECISION_AUDIT_SCHEMA, data=decision_audit, status=output_status, input_fingerprints=input_fingerprints),
            "topology_refusion_report": self._write_sidecar(context=context, filename="topology_refusion_report.json", schema_name=TOPOLOGY_REFUSION_REPORT_SCHEMA_NAME, schema=TOPOLOGY_REFUSION_REPORT_SCHEMA, data={"document_id": document_id, "pre_review": pre_review_refusion, "decision_audit_status": decision_audit["decision_status"], "post_review": {"physical_arrow_status_summary": dict(arrow_statuses), "template_role_status_summary": dict(template_statuses), "unresolved_object_count": len(unresolved)}, "topology_fusion_status": fusion_status, "release_to_scope": confirmed, "release_to_graph": False, "release_to_csv": False, "false_release_count": 0}, status=output_status, input_fingerprints=input_fingerprints),
        })
        updated_topology = deepcopy(data["reaction_topology"])
        updated_topology.update({"topology_output_path": str(destination / "reaction_topology.json"), "parser_version": RESOLVER_VERSION, "unresolved_objects": unresolved, "status_summary": dict(Counter([fusion_status, *[item["failure_category"] for item in unresolved]])), "document_status": "TOPOLOGY_CONFIRMED" if confirmed else "REVIEW_REQUIRED"})
        updated_scope = deepcopy(data["scope_semantics"])
        updated_scope.update({"source_topology_path": str(destination / "reaction_topology.json"), "resolver_version": RESOLVER_VERSION, "unresolved_objects": unresolved, "status_summary": dict(Counter(["SCOPE_SEMANTICS_CONFIRMED" if confirmed else "REVIEW_REQUIRED", *[item["failure_category"] for item in unresolved]])), "document_status": "SCOPE_SEMANTICS_CONFIRMED" if confirmed else "REVIEW_REQUIRED", "topology_fusion": {"source_topology_status": updated_topology["document_status"], "status": fusion_status, "evidence_refs": [], "reason": None if confirmed else "TOPOLOGY_RESUME_EVIDENCE_INCOMPLETE"}})
        paths["reaction_topology"] = self._write_sidecar(context=context, filename="reaction_topology.json", schema_name="chem_workflow.reaction_topology", schema=REACTION_TOPOLOGY_SCHEMA, data=updated_topology, status=output_status, input_fingerprints=input_fingerprints)
        paths["scope_semantics"] = self._write_sidecar(context=context, filename="scope_semantics.json", schema_name="chem_workflow.scope_semantics", schema=SCOPE_SEMANTICS_SCHEMA, data=updated_scope, status=output_status, input_fingerprints=input_fingerprints)

        report = {
            "document_id": document_id, "resume_status": fusion_status,
            "input_artifacts": {name: str(record.path) for name, record in verified.items()},
            "input_validation": {name: {"sha256": record.source_sha256, "checkpoint_path": str(record.checkpoint_path) if record.checkpoint_path else None, "upstream_status": record.envelope["status"]} for name, record in verified.items()},
            "unresolved_object_count": len(unresolved), "targeted_review_count": len(review_items),
            "template_role_status_summary": dict(template_statuses), "caption_status_summary": dict(caption_statuses),
            "physical_arrow_status_summary": dict(arrow_statuses), "direction_inheritance_status_summary": dict(inheritance_statuses),
            "root_cause_group_count": len(root_causes), "review_decision_status": decision_audit["decision_status"],
            "topology_fusion_status": fusion_status, "release_to_scope": confirmed, "release_to_graph": False,
            "release_to_csv": False, "false_release_count": 0, "outputs": {name: str(path) for name, path in paths.items()},
        }
        issues = [] if confirmed else [{"code": "TOPOLOGY_REVIEW_REQUIRED", "message": "Topology resume preserved unresolved label/template evidence; no formal Scope release was produced.", "severity": "WARNING", "details": {"unresolved_object_count": len(unresolved)}}]
        return ModuleExecution(status=output_status, data=report, issues=issues, metrics={"unresolved_object_count": len(unresolved), "targeted_review_count": len(review_items), "false_release_count": 0})
