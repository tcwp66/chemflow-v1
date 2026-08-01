"""Deterministic identity for an unnumbered structure in a reaction figure.

A printed compound label is useful evidence, but it is not the only way to
identify a drawn structure.  A structure can also be uniquely bound by the
reaction event, its role in that event, its source coordinates, and the
hash-bound crop used for OCSR/review.

This module creates and validates that alternative identity.  It does not
infer chemistry, repair a structure, or grant release authority.
"""
from __future__ import annotations

from typing import Any

from chem_workflow.io import sha256_value


EVENT_ROLE_IDENTITY_TYPE = "EVENT_ROLE_COORDINATE"
FIGURE_OBJECT_IDENTITY_TYPE = "FIGURE_OBJECT_COORDINATE"
_ROLES = {"REACTANT", "PRODUCT", "INTERMEDIATE"}


def normalize_reaction_role(value: Any) -> str | None:
    normalized = str(value or "").strip().upper()
    aliases = {
        "REACTANT_INSTANCE": "REACTANT",
        "PRODUCT_INSTANCE": "PRODUCT",
        "REACTANT_TEMPLATE": "REACTANT",
        "PRODUCT_TEMPLATE": "PRODUCT",
    }
    normalized = aliases.get(normalized, normalized)
    return normalized if normalized in _ROLES else None


def build_event_role_identity(
    *,
    structure_id: str,
    segment_id: str,
    source_crop_sha256: str | None,
    sources: tuple[dict[str, Any], ...],
) -> dict[str, Any] | None:
    """Build one event/role identity from already-bound public facts."""

    for source in sources:
        nested = source.get("event_role_identity") if isinstance(source, dict) else None
        if valid_event_role_identity(nested, source_crop_sha256=source_crop_sha256):
            return dict(nested)

    def first(keys: tuple[str, ...]) -> Any:
        for source in sources:
            if not isinstance(source, dict):
                continue
            for key in keys:
                value = source.get(key)
                if value is not None and value != "" and value != []:
                    return value
        return None

    event_id = first(("reaction_event_id", "reaction_id", "topology_reaction_id", "event_id"))
    role = normalize_reaction_role(first(("reaction_role", "role")))
    figure_id = first(("figure_id",))
    structure_object_id = first(("figure_object_id", "structure_object_id"))
    page_number = first(("page_number",))
    source_bbox = first((
        "source_bbox",
        "bbox_page",
        "bbox_figure",
        "content_bbox_pdf",
        "bbox",
    ))
    if source_bbox is None:
        for source in sources:
            plan = source.get("input_plan") if isinstance(source, dict) else None
            if isinstance(plan, dict):
                source_bbox = plan.get("content_bbox_pdf") or plan.get("clip_bbox_pdf")
                if source_bbox is not None:
                    break

    if (
        not isinstance(source_crop_sha256, str)
        or len(source_crop_sha256) != 64
        or not _valid_bbox(source_bbox)
    ):
        return None

    payload: dict[str, Any] = {
        "identity_type": (
            EVENT_ROLE_IDENTITY_TYPE
            if isinstance(event_id, str) and event_id.strip() and role is not None
            else FIGURE_OBJECT_IDENTITY_TYPE
        ),
        "structure_id": structure_id,
        "segment_id": segment_id,
        "figure_id": figure_id if isinstance(figure_id, str) and figure_id else None,
        "structure_object_id": (
            structure_object_id
            if isinstance(structure_object_id, str) and structure_object_id
            else None
        ),
        "page_number": page_number if isinstance(page_number, int) else None,
        "source_bbox": [float(value) for value in source_bbox] if _valid_bbox(source_bbox) else None,
        "source_crop_sha256": source_crop_sha256,
        "binding_basis": (
            [
                "REACTION_EVENT",
                "REACTION_ROLE",
                "SOURCE_COORDINATE_OR_OBJECT",
                "HASH_BOUND_SOURCE_CROP",
            ]
            if isinstance(event_id, str) and event_id.strip() and role is not None
            else [
                "FIGURE_STRUCTURE_OBJECT",
                "SOURCE_COORDINATE",
                "HASH_BOUND_SOURCE_CROP",
            ]
        ),
    }
    if payload["identity_type"] == EVENT_ROLE_IDENTITY_TYPE:
        payload["reaction_event_id"] = event_id.strip()
        payload["reaction_role"] = role
    elif not (
        isinstance(structure_object_id, str)
        and structure_object_id.strip()
        and _valid_bbox(source_bbox)
    ):
        # A coordinate-only crop without either a printed label or a topology
        # object is not a sufficiently stable replacement identity.
        return None
    payload["identity_sha256"] = sha256_value(payload)
    return payload


def valid_event_role_identity(
    value: Any,
    *,
    source_crop_sha256: str | None = None,
) -> bool:
    if not isinstance(value, dict):
        return False
    common_required = {
        "identity_type",
        "structure_id",
        "segment_id",
        "figure_id",
        "structure_object_id",
        "page_number",
        "source_bbox",
        "source_crop_sha256",
        "binding_basis",
        "identity_sha256",
    }
    identity_type = value.get("identity_type")
    required = (
        common_required | {"reaction_event_id", "reaction_role"}
        if identity_type == EVENT_ROLE_IDENTITY_TYPE
        else common_required
    )
    if set(value) != required:
        return False
    if identity_type not in {
        EVENT_ROLE_IDENTITY_TYPE,
        FIGURE_OBJECT_IDENTITY_TYPE,
    }:
        return False
    if identity_type == EVENT_ROLE_IDENTITY_TYPE and (
        not isinstance(value.get("reaction_event_id"), str)
        or not value["reaction_event_id"].strip()
        or normalize_reaction_role(value.get("reaction_role")) is None
    ):
        return False
    if not all(
        isinstance(value.get(field), str) and value[field].strip()
        for field in ("structure_id", "segment_id")
    ):
        return False
    crop_hash = value.get("source_crop_sha256")
    if not isinstance(crop_hash, str) or len(crop_hash) != 64:
        return False
    if source_crop_sha256 is not None and crop_hash != source_crop_sha256:
        return False
    has_object = (
        isinstance(value.get("structure_object_id"), str)
        and value["structure_object_id"].strip()
    )
    if not _valid_bbox(value.get("source_bbox")):
        return False
    if identity_type == FIGURE_OBJECT_IDENTITY_TYPE and (
        not has_object or not _valid_bbox(value.get("source_bbox"))
    ):
        return False
    basis = value.get("binding_basis")
    if not isinstance(basis, list) or not basis or not all(
        isinstance(item, str) and item for item in basis
    ):
        return False
    expected = dict(value)
    declared = expected.pop("identity_sha256")
    return isinstance(declared, str) and declared == sha256_value(expected)


def _valid_bbox(value: Any) -> bool:
    return (
        isinstance(value, (list, tuple))
        and len(value) == 4
        and all(isinstance(item, (int, float)) for item in value)
        and float(value[2]) > float(value[0])
        and float(value[3]) > float(value[1])
    )
