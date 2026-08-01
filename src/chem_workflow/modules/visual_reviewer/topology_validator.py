"""Topology-first validation for blinded visual structure reviews.

The reviewer is allowed to describe what is visible in a source crop and in an
RDKit rendering.  It is *not* allowed to decide release, create a molecular
graph, or reject a candidate merely because its depiction is rotated, mirrored
(when stereo is not implicated), or laid out differently.  This module turns
that bounded observation into a deterministic, auditable validation result.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


TOPOLOGY_REVIEW_CONTRACT = "visual-review-v6-semantic-structural-audit"

CONNECTIVITY_REVIEW_STATUS = {
    "CONNECTIVITY_VISUAL_PASS",
    "CONNECTIVITY_MISMATCH",
    "SUBSTITUENT_ATTACHMENT_MISMATCH",
    "BOND_ORDER_MISMATCH",
    "RING_TOPOLOGY_MISMATCH",
    "ATOM_OR_CHARGE_MISMATCH",
    "CONNECTIVITY_EVIDENCE_INSUFFICIENT",
}
STEREO_REVIEW_STATUS = {
    "STEREO_VISUAL_PASS",
    "STEREO_NOT_APPLICABLE",
    "STEREO_UNRESOLVED",
    "STEREO_MISMATCH",
    "STEREO_EVIDENCE_INSUFFICIENT",
    "MIRROR_DEPICTION_STEREO_RISK",
}
DEPICTION_EQUIVALENCE_STATUS = {
    "DEPICTION_EQUIVALENT",
    "DEPICTION_ORIENTATION_CHANGED",
    "SYMMETRIC_SUBGRAPH_EXCHANGED",
    "DEPICTION_COMPARISON_UNRESOLVED",
}
MISMATCH_CATEGORIES = {
    "SUBSTITUENT_ATTACHMENT_MISMATCH",
    "BOND_ORDER_MISMATCH",
    "RING_TOPOLOGY_MISMATCH",
    "ATOM_OR_CHARGE_MISMATCH",
    "STEREO_MISMATCH",
}
STEREO_GEOMETRY_STATUS = {"CONFIRMED", "UNRESOLVED", "MISMATCH"}
STEREO_GEOMETRY_TYPE = {"WEDGE_HASH", "DOUBLE_BOND"}
STEREO_BOND_MARK = {"SOLID_WEDGE", "HASHED_WEDGE", "PLAIN_DOUBLE_BOND", "CROSSED_DOUBLE_BOND"}
STEREO_CONFIGURATION_RELATION = {"SAME_CONFIGURATION", "OPPOSITE_CONFIGURATION", "UNRESOLVED"}
_ORIENTATION_WORDS = {
    "left", "right", "above", "below", "upper", "lower", "position",
    "orientation", "rotat", "layout", "mirror", "side", "左", "右", "上",
    "下", "位置", "方向", "旋转", "布局", "镜像", "两侧",
}
_TOPOLOGY_WORDS = {
    "anchor", "attach", "bond", "ring", "aromatic", "element", "atom",
    "charge", "substituent", "connect", "topolog", "stereo", "component",
    "graph", "环", "键", "连接", "取代", "芳香", "原子", "电荷", "手性",
    "立体", "锚", "子图", "骨架", "键级", "同位素",
}
_TOPOLOGY_RELATION_WORDS = {
    "attach", "bond", "ring", "aromatic", "element", "charge", "connect", "topolog", "stereo", "graph",
    "环", "键", "连接", "芳香", "原子", "电荷", "手性", "立体", "锚", "子图", "骨架", "键级",
}
_CONNECTIVITY_CRITICAL_ANCHOR_TYPES = {
    "MOLECULAR_COMPONENT",
    "UNIQUE_HETEROATOM",
    "RING_SYSTEM",
    "RING_SUBSTITUTION_POINT",
}


@dataclass(frozen=True)
class VisualReviewValidation:
    """A deterministic verdict over an observation-only review payload."""

    status: str
    issues: tuple[str, ...]
    normalized_review: dict[str, Any] | None


def _is_bbox(value: object) -> bool:
    return (
        isinstance(value, list)
        and len(value) == 4
        and all(isinstance(item, (int, float)) and not isinstance(item, bool) for item in value)
        and value[0] < value[2]
        and value[1] < value[3]
    )


def _is_confidence(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 1


def is_orientation_only_reason(text: str) -> bool:
    """Return true only for a screen-layout claim without graph evidence.

    A molecule can legitimately be redrawn in any orientation.  A phrase such
    as ``the substituent is on the left`` therefore has no decision-making
    value.  In contrast, ``the substituent is attached to a different ring
    atom`` remains a topology claim even if the reviewer also mentions a
    direction while locating the image region.
    """

    folded = text.casefold()
    return any(word in folded for word in _ORIENTATION_WORDS) and not any(word in folded for word in _TOPOLOGY_RELATION_WORDS)


def topology_reference(audit_summary: dict[str, Any] | None) -> dict[str, Any]:
    """Expose graph-derived anchor *identifiers*, never a structure string.

    The IDs make a reviewer name a local relationship rather than a screen
    direction.  They are calculated only from the already-rendered RDKit audit
    summary; this function neither parses nor changes the candidate molecule.
    """

    summary = audit_summary if isinstance(audit_summary, dict) else {}
    anchors: list[dict[str, Any]] = [
        {
            "anchor_id": "anchor:component:1",
            "anchor_type": "MOLECULAR_COMPONENT",
            "element_or_group": "component",
            "local_environment_signature": "whole_component",
            "evidence_bbox": None,
            "confidence": 1.0,
        }
    ]
    elements = summary.get("elements") if isinstance(summary.get("elements"), dict) else {}
    for element, count in sorted(elements.items()):
        if isinstance(element, str) and isinstance(count, int) and count == 1 and element not in {"C", "H"}:
            anchors.append(
                {
                    "anchor_id": f"anchor:unique-element:{element}",
                    "anchor_type": "UNIQUE_HETEROATOM",
                    "element_or_group": element,
                    "local_environment_signature": f"unique_element:{element}",
                    "evidence_bbox": None,
                    "confidence": 1.0,
                }
            )
    rings = summary.get("rings") if isinstance(summary.get("rings"), list) else []
    for ring in rings:
        if not isinstance(ring, dict) or not isinstance(ring.get("ring_id"), str):
            continue
        ring_id = str(ring["ring_id"])
        anchors.append(
            {
                "anchor_id": f"anchor:ring:{ring_id}",
                "anchor_type": "RING_SYSTEM",
                "element_or_group": "aromatic_ring" if ring.get("is_aromatic") is True else "ring",
                "local_environment_signature": f"size:{ring.get('size')};aromatic:{bool(ring.get('is_aromatic'))}",
                "evidence_bbox": None,
                "confidence": 1.0,
            }
        )
    substitutions = summary.get("substitution_positions") if isinstance(summary.get("substitution_positions"), list) else []
    for item in substitutions:
        if not isinstance(item, dict):
            continue
        ring_id = item.get("ring_id")
        position = item.get("ring_position")
        external = item.get("external_neighbors")
        if not isinstance(ring_id, str) or not ring_id or not isinstance(position, int) or position < 1 or not isinstance(external, list):
            continue
        neighbours = [
            f"{entry.get('element')}:{entry.get('bond_type')}"
            for entry in external
            if isinstance(entry, dict) and isinstance(entry.get("element"), str) and isinstance(entry.get("bond_type"), str)
        ]
        if not neighbours:
            continue
        anchors.append(
            {
                "anchor_id": f"anchor:substitution:{ring_id}:{position}",
                "anchor_type": "RING_SUBSTITUTION_POINT",
                "element_or_group": ",".join(sorted(neighbours)),
                "local_environment_signature": f"ring:{ring_id};position:{position};external:{','.join(sorted(neighbours))}",
                "evidence_bbox": None,
                "confidence": 1.0,
            }
        )
    stereo = summary.get("stereo") if isinstance(summary.get("stereo"), dict) else {}
    stereo_markers = [
        *(item for item in stereo.get("atom_indices", []) if isinstance(item, int) and not isinstance(item, bool)),
        *(item for item in stereo.get("bond_indices", []) if isinstance(item, int) and not isinstance(item, bool)),
    ]
    if stereo.get("has_stereo_marking") is True:
        # A reviewer is not given atom indices.  The deterministic identifiers
        # merely require each visible stereo mark to be observed and compared
        # locally, including in molecules with more than one marked center.
        for index in range(max(1, len(stereo_markers))):
            anchors.append(
                {
                    "anchor_id": f"anchor:stereo:{index + 1}",
                    "anchor_type": "STEREO_CENTER_OR_BOND",
                    "element_or_group": "stereo",
                    "local_environment_signature": "rdkit_stereo_marking_present",
                    "evidence_bbox": None,
                    "confidence": 1.0,
                }
            )
    return {
        "comparison_principle": (
            "Compare molecular graph relationships only. Ignore global rotation, translation, "
            "layout, ring orientation, and non-stereo mirror depictions."
        ),
        "anchors": anchors,
        "allowed_depiction_variants": [
            "DEPICTION_EQUIVALENT",
            "DEPICTION_ORIENTATION_CHANGED",
            "SYMMETRIC_SUBGRAPH_EXCHANGED",
        ],
        "subgraph_equivalence_policy": (
            "Exchange is permitted only when element composition, bond order, charge, ring topology, "
            "isotope, stereo, and attachment environment are equivalent."
        ),
    }


def _connectivity_critical_anchor_ids(anchors: list[object]) -> set[str]:
    """Return the candidate-derived anchors that a positive visual pass must cover.

    A whole-component assertion cannot verify a cyclopropyl-versus-cyclobutyl
    error, an aryl regioisomer, or a missing heteroatom.  These anchors do not
    let the reviewer alter a graph; they only make a claimed match specific
    enough to be falsifiable from the source crop and RDKit depiction.
    """

    return {
        str(item["anchor_id"])
        for item in anchors
        if isinstance(item, dict)
        and item.get("anchor_type") in _CONNECTIVITY_CRITICAL_ANCHOR_TYPES
        and isinstance(item.get("anchor_id"), str)
    }


def _validate_anchor_comparisons(
    value: object,
    known_anchor_ids: set[str],
    *,
    required_match_anchor_ids: set[str],
) -> list[str]:
    if not isinstance(value, list) or not value:
        return ["ANCHOR_COMPARISONS_MISSING"]
    issues: list[str] = []
    compared: dict[str, str] = {}
    for index, item in enumerate(value):
        prefix = f"ANCHOR_COMPARISON_{index}"
        if not isinstance(item, dict):
            issues.append(f"{prefix}_INVALID")
            continue
        anchor_id = item.get("anchor_id")
        if anchor_id not in known_anchor_ids:
            issues.append(f"{prefix}_ANCHOR_UNKNOWN")
        comparison_status = item.get("comparison_status")
        if comparison_status not in {"MATCH", "MISMATCH", "UNRESOLVED"}:
            issues.append(f"{prefix}_STATUS_INVALID")
        elif isinstance(anchor_id, str) and anchor_id in known_anchor_ids:
            if anchor_id in compared:
                issues.append(f"{prefix}_ANCHOR_DUPLICATE")
            compared[anchor_id] = str(comparison_status)
        if not _is_bbox(item.get("source_region")) or not _is_bbox(item.get("render_region")):
            issues.append(f"{prefix}_REGION_INVALID")
        description = item.get("local_relationship_description")
        if not isinstance(description, str) or not description.strip():
            issues.append(f"{prefix}_RELATIONSHIP_MISSING")
        elif is_orientation_only_reason(description):
            issues.append(f"{prefix}_ORIENTATION_ONLY_REASON")
        if not _is_confidence(item.get("confidence")):
            issues.append(f"{prefix}_CONFIDENCE_INVALID")
    if required_match_anchor_ids:
        missing = sorted(required_match_anchor_ids - set(compared))
        unresolved = sorted(anchor_id for anchor_id in required_match_anchor_ids if compared.get(anchor_id) != "MATCH")
        if missing:
            issues.append("CONNECTIVITY_PASS_ANCHOR_COVERAGE_REQUIRED:" + ",".join(missing))
        if unresolved:
            issues.append("CONNECTIVITY_PASS_ANCHOR_MATCH_REQUIRED:" + ",".join(unresolved))
    return issues


def _validate_subgraph_equivalence(value: object) -> list[str]:
    if not isinstance(value, dict):
        return ["SUBGRAPH_EQUIVALENCE_INVALID"]
    status = value.get("subgraph_equivalence_status")
    if status not in {"NOT_APPLICABLE", "EQUIVALENT", "SYMMETRIC_SUBGRAPH_EXCHANGED", "NON_EQUIVALENT", "UNRESOLVED"}:
        return ["SUBGRAPH_EQUIVALENCE_STATUS_INVALID"]
    for key in ("exchangeable_subgraph_pairs", "non_equivalent_subgraph_conflicts"):
        if not isinstance(value.get(key), list):
            return [f"{key.upper()}_INVALID"]
    return []


def _validate_mismatch_evidence(value: object, known_anchor_ids: set[str], *, required: bool) -> list[str]:
    if not isinstance(value, list):
        return ["MISMATCH_EVIDENCE_INVALID"]
    if required and not value:
        return ["MISMATCH_EVIDENCE_REQUIRED"]
    issues: list[str] = []
    for index, item in enumerate(value):
        prefix = f"MISMATCH_EVIDENCE_{index}"
        if not isinstance(item, dict):
            issues.append(f"{prefix}_INVALID")
            continue
        if item.get("mismatch_type") not in MISMATCH_CATEGORIES:
            issues.append(f"{prefix}_TYPE_INVALID")
        if not _is_bbox(item.get("source_region")) or not _is_bbox(item.get("render_region")):
            issues.append(f"{prefix}_REGION_INVALID")
        anchor_ids = item.get("compared_anchor_ids")
        if not isinstance(anchor_ids, list) or not anchor_ids or any(anchor not in known_anchor_ids for anchor in anchor_ids):
            issues.append(f"{prefix}_ANCHORS_INVALID")
        description = item.get("local_relationship_description")
        if not isinstance(description, str) or not description.strip():
            issues.append(f"{prefix}_RELATIONSHIP_MISSING")
        elif is_orientation_only_reason(description):
            issues.append("DEPICTION_ORIENTATION_REASON_REJECTED")
        if not _is_confidence(item.get("confidence")):
            issues.append(f"{prefix}_CONFIDENCE_INVALID")
    return issues


def _stereo_anchor_ids(anchors: list[object]) -> set[str]:
    return {
        str(item["anchor_id"])
        for item in anchors
        if isinstance(item, dict)
        and item.get("anchor_type") == "STEREO_CENTER_OR_BOND"
        and isinstance(item.get("anchor_id"), str)
    }


def _valid_marks_for_geometry(geometry_type: object, source_mark: object, render_mark: object) -> bool:
    if geometry_type == "WEDGE_HASH":
        return source_mark in {"SOLID_WEDGE", "HASHED_WEDGE"} and render_mark in {"SOLID_WEDGE", "HASHED_WEDGE"}
    if geometry_type == "DOUBLE_BOND":
        return source_mark in {"PLAIN_DOUBLE_BOND", "CROSSED_DOUBLE_BOND"} and render_mark in {"PLAIN_DOUBLE_BOND", "CROSSED_DOUBLE_BOND"}
    return False


def _validate_stereo_geometry_observations(
    value: object,
    *,
    stereo_anchor_ids: set[str],
    stereo_status: object,
) -> list[str]:
    """Require source-to-render evidence before a visual stereo pass.

    A solid wedge in one depiction and a hashed wedge in another are allowed:
    the reviewer records whether their *local stereochemical relationship* is
    the same.  This avoids treating a valid redraw as a mismatch while never
    deriving an absolute descriptor from pixels.
    """

    if not isinstance(value, list):
        return ["STEREO_GEOMETRY_OBSERVATIONS_INVALID"]
    if not stereo_anchor_ids:
        return ["STEREO_GEOMETRY_NOT_APPLICABLE_CONFLICT"] if value else []
    issues: list[str] = []
    observed_ids: set[str] = set()
    confirmed_ids: set[str] = set()
    mismatch_ids: set[str] = set()
    for index, item in enumerate(value):
        prefix = f"STEREO_GEOMETRY_{index}"
        if not isinstance(item, dict):
            issues.append(f"{prefix}_INVALID")
            continue
        required = {
            "anchor_id", "status", "geometry_type", "source_region", "render_region", "source_mark", "render_mark",
            "configuration_relation", "local_relationship_description", "confidence",
        }
        if set(item) != required:
            issues.append(f"{prefix}_SCHEMA_INVALID")
            continue
        anchor_id = item.get("anchor_id")
        if anchor_id not in stereo_anchor_ids:
            issues.append(f"{prefix}_ANCHOR_INVALID")
            continue
        if anchor_id in observed_ids:
            issues.append(f"{prefix}_ANCHOR_DUPLICATE")
        observed_ids.add(str(anchor_id))
        status = item.get("status")
        geometry_type = item.get("geometry_type")
        relation = item.get("configuration_relation")
        if status not in STEREO_GEOMETRY_STATUS:
            issues.append(f"{prefix}_STATUS_INVALID")
        if geometry_type not in STEREO_GEOMETRY_TYPE:
            issues.append(f"{prefix}_TYPE_INVALID")
        if relation not in STEREO_CONFIGURATION_RELATION:
            issues.append(f"{prefix}_RELATION_INVALID")
        if not _is_bbox(item.get("source_region")) or not _is_bbox(item.get("render_region")):
            issues.append(f"{prefix}_REGION_INVALID")
        if item.get("source_mark") not in STEREO_BOND_MARK or item.get("render_mark") not in STEREO_BOND_MARK:
            issues.append(f"{prefix}_MARK_INVALID")
        elif status in {"CONFIRMED", "MISMATCH"} and not _valid_marks_for_geometry(geometry_type, item.get("source_mark"), item.get("render_mark")):
            issues.append(f"{prefix}_MARK_TYPE_CONFLICT")
        description = item.get("local_relationship_description")
        if not isinstance(description, str) or not description.strip():
            issues.append(f"{prefix}_RELATIONSHIP_MISSING")
        elif is_orientation_only_reason(description):
            issues.append(f"{prefix}_ORIENTATION_ONLY_REASON")
        if not _is_confidence(item.get("confidence")):
            issues.append(f"{prefix}_CONFIDENCE_INVALID")
        if status == "CONFIRMED":
            confirmed_ids.add(str(anchor_id))
            if relation != "SAME_CONFIGURATION":
                issues.append(f"{prefix}_CONFIRMED_RELATION_INVALID")
        elif status == "MISMATCH":
            mismatch_ids.add(str(anchor_id))
            if relation != "OPPOSITE_CONFIGURATION":
                issues.append(f"{prefix}_MISMATCH_RELATION_INVALID")
        elif status == "UNRESOLVED" and relation != "UNRESOLVED":
            issues.append(f"{prefix}_UNRESOLVED_RELATION_INVALID")
    if stereo_status == "STEREO_VISUAL_PASS":
        if observed_ids != stereo_anchor_ids:
            issues.append("STEREO_PASS_ANCHOR_COVERAGE_REQUIRED")
        if confirmed_ids != stereo_anchor_ids or mismatch_ids:
            issues.append("STEREO_PASS_GEOMETRY_CONFIRMATION_REQUIRED")
    elif stereo_status in {"STEREO_MISMATCH", "MIRROR_DEPICTION_STEREO_RISK"}:
        if not mismatch_ids:
            issues.append("STEREO_MISMATCH_GEOMETRY_EVIDENCE_REQUIRED")
    elif any(item.get("status") in {"CONFIRMED", "MISMATCH"} for item in value if isinstance(item, dict)):
        issues.append("STEREO_GEOMETRY_STATUS_CONFLICT")
    return issues


def validate_topology_review(review: object, *, topology: dict[str, Any], stereo_expected: bool) -> VisualReviewValidation:
    """Validate an observation-only visual verdict without making a release decision."""

    if not isinstance(review, dict):
        return VisualReviewValidation("REVIEWER_INVALID_OUTPUT", ("REVIEW_NOT_OBJECT",), None)
    anchors = topology.get("anchors") if isinstance(topology.get("anchors"), list) else []
    known_anchor_ids = {str(item.get("anchor_id")) for item in anchors if isinstance(item, dict) and isinstance(item.get("anchor_id"), str)}
    stereo_anchor_ids = _stereo_anchor_ids(anchors)
    issues: list[str] = []
    connectivity = review.get("connectivity_review_status")
    stereo = review.get("stereo_review_status")
    depiction = review.get("depiction_equivalence_status")
    if connectivity not in CONNECTIVITY_REVIEW_STATUS:
        issues.append("CONNECTIVITY_REVIEW_STATUS_INVALID")
    if stereo not in STEREO_REVIEW_STATUS:
        issues.append("STEREO_REVIEW_STATUS_INVALID")
    if depiction not in DEPICTION_EQUIVALENCE_STATUS:
        issues.append("DEPICTION_EQUIVALENCE_STATUS_INVALID")
    categories = review.get("mismatch_categories")
    categories_valid = (
        isinstance(categories, list)
        and all(isinstance(category, str) and category in MISMATCH_CATEGORIES for category in categories)
        and len(set(categories)) == len(categories)
    )
    if not categories_valid:
        issues.append("MISMATCH_CATEGORIES_INVALID")
    connectivity_pass = connectivity == "CONNECTIVITY_VISUAL_PASS"
    issues.extend(
        _validate_anchor_comparisons(
            review.get("anchor_comparisons"),
            known_anchor_ids,
            required_match_anchor_ids=_connectivity_critical_anchor_ids(anchors) if connectivity_pass else set(),
        )
    )
    issues.extend(_validate_subgraph_equivalence(review.get("subgraph_equivalence")))
    connectivity_mismatch = connectivity in {
        "CONNECTIVITY_MISMATCH", "SUBSTITUENT_ATTACHMENT_MISMATCH", "BOND_ORDER_MISMATCH",
        "RING_TOPOLOGY_MISMATCH", "ATOM_OR_CHARGE_MISMATCH",
    }
    stereo_mismatch = stereo in {"STEREO_MISMATCH", "MIRROR_DEPICTION_STEREO_RISK"}
    issues.extend(_validate_mismatch_evidence(review.get("mismatch_evidence"), known_anchor_ids, required=connectivity_mismatch or stereo_mismatch))
    if categories_valid:
        assert isinstance(categories, list)
        connectivity_categories = {
            "SUBSTITUENT_ATTACHMENT_MISMATCH",
            "BOND_ORDER_MISMATCH",
            "RING_TOPOLOGY_MISMATCH",
            "ATOM_OR_CHARGE_MISMATCH",
        }
        present_connectivity_categories = set(categories) & connectivity_categories
        if connectivity_mismatch and not present_connectivity_categories:
            issues.append("CONNECTIVITY_MISMATCH_CATEGORY_REQUIRED")
        if not connectivity_mismatch and present_connectivity_categories:
            issues.append("CONNECTIVITY_STATUS_CATEGORY_CONFLICT")
        if stereo_mismatch and "STEREO_MISMATCH" not in categories:
            issues.append("STEREO_MISMATCH_CATEGORY_REQUIRED")
        if not stereo_mismatch and "STEREO_MISMATCH" in categories:
            issues.append("STEREO_STATUS_CATEGORY_CONFLICT")
        evidence = review.get("mismatch_evidence")
        if isinstance(evidence, list):
            for item in evidence:
                if isinstance(item, dict) and item.get("mismatch_type") not in categories:
                    issues.append("MISMATCH_EVIDENCE_CATEGORY_CONFLICT")
    if connectivity_mismatch and depiction in {"DEPICTION_ORIENTATION_CHANGED", "SYMMETRIC_SUBGRAPH_EXCHANGED"}:
        issues.append("DEPICTION_AND_CONNECTIVITY_CONFLICT")
    subgraph = review.get("subgraph_equivalence")
    if isinstance(subgraph, dict):
        subgraph_status = subgraph.get("subgraph_equivalence_status")
        if depiction == "SYMMETRIC_SUBGRAPH_EXCHANGED":
            if subgraph_status != "SYMMETRIC_SUBGRAPH_EXCHANGED" or not subgraph.get("exchangeable_subgraph_pairs"):
                issues.append("SYMMETRIC_SUBGRAPH_EVIDENCE_REQUIRED")
        elif subgraph_status == "SYMMETRIC_SUBGRAPH_EXCHANGED":
            issues.append("SUBGRAPH_STATUS_DEPICTION_CONFLICT")
        if depiction in {"DEPICTION_EQUIVALENT", "DEPICTION_ORIENTATION_CHANGED"} and subgraph_status == "NON_EQUIVALENT":
            issues.append("DEPICTION_SUBGRAPH_CONFLICT")
    if not stereo_expected and stereo not in {"STEREO_NOT_APPLICABLE", "STEREO_EVIDENCE_INSUFFICIENT"}:
        issues.append("STEREO_NOT_APPLICABLE_CONFLICT")
    if stereo_expected and stereo == "STEREO_NOT_APPLICABLE":
        issues.append("STEREO_EXPECTED_CONFLICT")
    if stereo_expected and not stereo_anchor_ids:
        issues.append("STEREO_ANCHORS_MISSING")
    issues.extend(
        _validate_stereo_geometry_observations(
            review.get("stereo_geometry_observations"),
            stereo_anchor_ids=stereo_anchor_ids,
            stereo_status=stereo,
        )
    )
    if "DEPICTION_ORIENTATION_REASON_REJECTED" in issues:
        return VisualReviewValidation("DEPICTION_ORIENTATION_REASON_REJECTED", tuple(dict.fromkeys(issues)), None)
    if issues:
        return VisualReviewValidation("REVIEWER_INVALID_OUTPUT", tuple(dict.fromkeys(issues)), None)
    return VisualReviewValidation("VALID", (), dict(review))
