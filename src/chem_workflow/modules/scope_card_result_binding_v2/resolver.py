"""Resolve declared ScopeCard/result-line bindings without label inference.

The legacy ScopeCard producer is intentionally left untouched.  This module
publishes a separate v2 artifact that can only promote an unlabeled card when
both its declared structure and result-line regions are strictly contained in
the same declared card region and all one-to-one resources are unique.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path
import re
from typing import Any

from chem_workflow.interfaces.base_module import BaseModule, ModuleExecution
from chem_workflow.io import load_json, sha256_file, sha256_value
from chem_workflow.schemas.scope_instances_v2 import (
    SCOPE_CARD_RESULT_BINDINGS_V2_SCHEMA,
    SCOPE_CARD_RESULT_BINDINGS_V2_SCHEMA_NAME,
    SCOPE_INSTANCE_V2_VERSION,
)
from chem_workflow.statuses.common import ModuleStatus


RESOLVER_VERSION = "scope-card-result-binding-resolver-v2.1.0"


@dataclass(frozen=True)
class ScopeCardResultBindingV2Settings:
    scope_cards_path: Path
    # Optional public structure-segment projection.  It is intentionally a
    # v2-only input: legacy ScopeCards remain read-only and are never edited
    # in place merely because their global grid partition was too broad.
    structure_segments_path: Path | None = None


def _envelope_data(path: Path) -> dict[str, Any]:
    value = load_json(path)
    if not isinstance(value, dict) or value.get("schema_name") != "chem_workflow.scope_cards" or not isinstance(value.get("data"), dict):
        raise ValueError(f"{path} must be a chem_workflow.scope_cards public artifact envelope")
    return value["data"]


def _refs(*sources: Any) -> list[str]:
    values: list[str] = []
    for source in sources:
        if isinstance(source, list):
            values.extend(value for value in source if isinstance(value, str) and value)
    return list(dict.fromkeys(values))


def _bbox(value: Any) -> list[float] | None:
    if not isinstance(value, list) or len(value) != 4:
        return None
    if not all(isinstance(item, (int, float)) for item in value):
        return None
    x0, y0, x1, y1 = (float(item) for item in value)
    if x1 <= x0 or y1 <= y0:
        return None
    return [x0, y0, x1, y1]


def _contains(container: list[float] | None, candidate: list[float] | None, *, tolerance: float = 1.0) -> bool:
    if container is None or candidate is None:
        return False
    return (
        candidate[0] >= container[0] - tolerance
        and candidate[1] >= container[1] - tolerance
        and candidate[2] <= container[2] + tolerance
        and candidate[3] <= container[3] + tolerance
    )


def _same_box(left: list[float] | None, right: list[float] | None, *, tolerance: float = 1.0) -> bool:
    return left is not None and right is not None and all(abs(a - b) <= tolerance for a, b in zip(left, right, strict=True))


def _union(left: list[float], right: list[float]) -> list[float]:
    return [
        min(left[0], right[0]), min(left[1], right[1]),
        max(left[2], right[2]), max(left[3], right[3]),
    ]


# This is deliberately narrower than the generic label normalizer.  It is
# used only when a legacy ScopeCard already has a non-null label but asks v2
# to recover the structure/result-line relation from geometry.  A condition
# OCR artefact such as ``35'C)24h`` must never be used as corroboration.
_CREDIBLE_COMPOUND_LABEL = re.compile(r"(?:\d{1,3}[A-Za-z]{0,3}(?:['′]\d*)?|[A-Za-z]{1,3}\d{1,3}(?:['′]\d*)?)\Z")


def _credible_compound_label(value: str | None) -> bool:
    return value is None or bool(_CREDIBLE_COMPOUND_LABEL.fullmatch(value.strip()))


class ScopeCardResultBindingResolverV2(BaseModule):
    stage_id = "scope_card_result_binding_resolver_v2"
    schema_name = SCOPE_CARD_RESULT_BINDINGS_V2_SCHEMA_NAME
    output_schema = SCOPE_CARD_RESULT_BINDINGS_V2_SCHEMA
    public_artifact_filename = "scope_card_result_bindings_v2_payload.json"
    public_envelope_filename = "scope_card_result_bindings_v2.json"
    producer_version = RESOLVER_VERSION

    def __init__(self, settings: ScopeCardResultBindingV2Settings) -> None:
        self.settings = settings

    def empty_data(self) -> dict[str, Any]:
        return {
            "document_id": "unavailable", "v2_contract_version": SCOPE_INSTANCE_V2_VERSION,
            "bindings": [], "unresolved_bindings": [],
            "release_to_graph": False, "release_to_csv": False, "false_release_count": 0,
        }

    def _structure_segments(self, document_id: str) -> tuple[dict[str, dict[str, Any]], Path | None]:
        """Load existing public segment geometry without invoking a detector.

        The public projection is accepted because the structure segmenter
        writes its selected segments there; an envelope is also accepted for
        callers that retain only the checkpoint artifact.  No segment is
        created, expanded, or relabelled here.
        """
        if self.settings.structure_segments_path is None:
            return {}, None
        path = self.settings.structure_segments_path.resolve()
        value = load_json(path)
        if not isinstance(value, dict):
            raise ValueError("structure_segments_path must contain a public structure_segments projection or envelope.")
        data = value.get("data") if isinstance(value.get("data"), dict) else value
        if not isinstance(data, dict) or data.get("document_id") != document_id:
            raise ValueError("structure_segments_path must share the ScopeCard document_id.")
        records: dict[str, dict[str, Any]] = {}
        for segment in data.get("segments", []):
            if not isinstance(segment, dict):
                continue
            segment_id = segment.get("segment_id")
            figure_id = segment.get("figure_id")
            region = _bbox(segment.get("bbox_figure"))
            if not isinstance(segment_id, str) or not segment_id or not isinstance(figure_id, str) or not figure_id or region is None:
                continue
            records[segment_id] = {
                "figure_id": figure_id,
                "bbox": region,
                "provenance_ids": [item for item in segment.get("provenance_ids", []) if isinstance(item, str) and item],
            }
        return records, path

    @staticmethod
    def _segment_candidates(
        *,
        candidate_ids: list[str],
        figure_id: str | None,
        segments: dict[str, dict[str, Any]],
        container: list[float],
    ) -> list[str]:
        """Return only pre-existing candidate IDs wholly inside one card."""
        if figure_id is None:
            return []
        return [
            candidate_id
            for candidate_id in candidate_ids
            if (segment := segments.get(candidate_id)) is not None
            and segment["figure_id"] == figure_id
            and _contains(container, segment["bbox"])
        ]

    @staticmethod
    def _unresolved(
        *,
        document_id: str,
        card_id: str,
        figure_id: str | None,
        structure_id: str | None,
        line_id: str | None,
        label: str | None,
        source_status: str | None,
        basis: list[str],
        card_region: list[float] | None,
        structure_region: list[float] | None,
        result_line_region: list[float] | None,
        card_region_sha256: str | None,
        candidate_structure_ids: list[str],
        refs: list[str],
        reason: str,
    ) -> dict[str, Any]:
        binding_id = "scope-card-result-binding-v2-" + sha256_value({
            "document_id": document_id, "scope_card_id": card_id, "structure_object_id": structure_id,
            "result_line_id": line_id, "source_mapping_status": source_status,
        })[:24]
        return {
            "binding_id": binding_id, "document_id": document_id, "scope_card_id": card_id,
            "figure_id": figure_id, "structure_object_id": structure_id, "result_line_id": line_id,
            "label": label, "source_mapping_status": source_status,
            "status": "STRUCTURE_RESULT_BINDING_UNRESOLVED", "binding_basis": basis,
            "card_region": card_region, "structure_region": structure_region,
            "result_line_region": result_line_region, "card_region_sha256": card_region_sha256,
            "candidate_structure_ids": candidate_structure_ids, "evidence_refs": refs, "reason": reason,
        }

    def execute(self, context, inputs: dict[str, dict[str, Any]]) -> ModuleExecution:
        del context, inputs
        cards_path = self.settings.scope_cards_path.resolve()
        cards = _envelope_data(cards_path)
        document_id = cards.get("document_id")
        if not isinstance(document_id, str) or not document_id:
            raise ValueError("ScopeCard input must declare a non-empty document_id")
        segments, segments_path = self._structure_segments(document_id)
        records = [self._draft(document_id, card, segments) for card in cards.get("cards", []) if isinstance(card, dict) and isinstance(card.get("scope_card_id"), str)]
        self._apply_one_to_one_conflicts(records)
        records.sort(key=lambda row: row["binding_id"])
        bound = [row for row in records if row["status"] == "RESULT_LINE_BOUND"]
        unresolved = [row for row in records if row["status"] != "RESULT_LINE_BOUND"]
        provenance = [self._provenance(row, cards_path, segments_path) for row in records]
        data = {
            "document_id": document_id, "v2_contract_version": SCOPE_INSTANCE_V2_VERSION,
            "bindings": bound, "unresolved_bindings": unresolved,
            "release_to_graph": False, "release_to_csv": False, "false_release_count": 0,
        }
        geometry_bound_count = sum("CARD_GEOMETRY_ONE_TO_ONE" in row["binding_basis"] for row in bound)
        local_segment_geometry_bound_count = sum(
            any(item in row["binding_basis"] for item in (
                "CARD_SEARCH_BAND_SEGMENT_ONE_TO_ONE",
                "CARD_REGION_SEGMENT_ONE_TO_ONE",
                "CARD_REGION_REBUILT_FROM_DECLARED_STRUCTURE_AND_RESULT_LINE",
            ))
            for row in bound
        )
        return ModuleExecution(
            status=ModuleStatus.SUCCESS if bound and not unresolved else ModuleStatus.REVIEW_REQUIRED if records else ModuleStatus.NO_DATA,
            data=data,
            provenance=provenance,
            metrics={
                "binding_count": len(records), "bound_count": len(bound), "unresolved_count": len(unresolved),
                "geometry_bound_count": geometry_bound_count,
                "local_segment_geometry_bound_count": local_segment_geometry_bound_count,
                "false_release_count": 0,
                "source_sha256": {
                    "scope_cards": sha256_file(cards_path),
                    "structure_segments": sha256_file(segments_path) if segments_path is not None else None,
                },
            },
        )

    @classmethod
    def _draft(cls, document_id: str, card: dict[str, Any], segments: dict[str, dict[str, Any]]) -> dict[str, Any]:
        card_id = str(card["scope_card_id"])
        figure_id = card.get("figure_id") if isinstance(card.get("figure_id"), str) and card.get("figure_id") else None
        structure_id = card.get("structure_object_id") if isinstance(card.get("structure_object_id"), str) and card.get("structure_object_id") else None
        line_id = card.get("result_line_id") if isinstance(card.get("result_line_id"), str) and card.get("result_line_id") else None
        source_status = card.get("mapping_status") if isinstance(card.get("mapping_status"), str) else None
        label = card.get("compound_label") if isinstance(card.get("compound_label"), str) and card.get("compound_label") else None
        source_card_region, structure_region, result_line_region = (_bbox(card.get(name)) for name in ("card_region", "structure_region", "result_line_region"))
        search_band = _bbox(card.get("structure_search_band"))
        card_region_sha256 = card.get("card_region_sha256") if isinstance(card.get("card_region_sha256"), str) and card.get("card_region_sha256") else None
        refs = _refs(card.get("evidence_refs")) or [f"scope-card:{card_id}"]
        candidate_structure_ids = list(dict.fromkeys(value for value in card.get("candidate_structure_ids", []) if isinstance(value, str) and value))
        basis = ["DECLARED_SCOPE_CARD_FIELDS", "LABEL_OPTIONAL"]
        card_region = source_card_region

        # An upstream ``INSTANCE_CONFIRMED`` mapping remains valid v2 input.
        # The optional segment projection is a recovery aid for incomplete
        # cards, not a retroactive reason to reinterpret a confirmed v1 card.
        if source_status == "INSTANCE_CONFIRMED" and all((figure_id, structure_id, line_id)):
            basis.append("EXISTING_SCOPE_CARD_RESULT_LINE")
            return {
                "binding_id": "scope-card-result-binding-v2-" + sha256_value({
                    "document_id": document_id, "scope_card_id": card_id, "structure_object_id": structure_id,
                    "result_line_id": line_id, "source_mapping_status": source_status,
                })[:24],
                "document_id": document_id, "scope_card_id": card_id, "figure_id": figure_id,
                "structure_object_id": structure_id, "result_line_id": line_id, "label": label,
                "source_mapping_status": source_status, "status": "RESULT_LINE_BOUND", "binding_basis": basis,
                "card_region": card_region, "structure_region": structure_region,
                "result_line_region": result_line_region, "card_region_sha256": card_region_sha256,
                "candidate_structure_ids": candidate_structure_ids, "evidence_refs": refs, "reason": None,
            }

        if source_status == "LABEL_CONFLICT":
            return cls._unresolved(
                document_id=document_id, card_id=card_id, figure_id=figure_id, structure_id=structure_id,
                line_id=line_id, label=label, source_status=source_status,
                basis=[*basis, "LABEL_CONFLICT_REQUIRES_REVIEW"], card_region=card_region,
                structure_region=structure_region, result_line_region=result_line_region,
                card_region_sha256=card_region_sha256, candidate_structure_ids=candidate_structure_ids,
                refs=refs, reason="LABEL_CONFLICT_REQUIRES_REVIEW",
            )
        if label is not None and not _credible_compound_label(label):
            return cls._unresolved(
                document_id=document_id, card_id=card_id, figure_id=figure_id, structure_id=structure_id,
                line_id=line_id, label=label, source_status=source_status,
                basis=[*basis, "NON_COMPOUND_LABEL_OBSERVATION"], card_region=card_region,
                structure_region=structure_region, result_line_region=result_line_region,
                card_region_sha256=card_region_sha256, candidate_structure_ids=candidate_structure_ids,
                refs=refs, reason="LABEL_OPTIONAL_OBSERVATION_NOT_CREDIBLE",
            )
        if figure_id is None or line_id is None or result_line_region is None:
            return cls._unresolved(
                document_id=document_id, card_id=card_id, figure_id=figure_id, structure_id=structure_id,
                line_id=line_id, label=label, source_status=source_status, basis=basis, card_region=card_region,
                structure_region=structure_region, result_line_region=result_line_region,
                card_region_sha256=card_region_sha256, candidate_structure_ids=candidate_structure_ids,
                refs=refs, reason="MISSING_DECLARED_SCOPE_CARD_RESULT_LINE_FIELDS",
            )

        # A missing structure object may only be recovered from the existing
        # candidate list when the public segment boxes make the declared card
        # search band exactly one-to-one.  This is a deterministic selection
        # among upstream candidates, never a new detection or a label guess.
        if structure_id is None:
            local_candidates = cls._segment_candidates(
                candidate_ids=candidate_structure_ids, figure_id=figure_id, segments=segments,
                container=search_band or source_card_region or result_line_region,
            )
            if len(local_candidates) != 1:
                return cls._unresolved(
                    document_id=document_id, card_id=card_id, figure_id=figure_id, structure_id=None,
                    line_id=line_id, label=label, source_status=source_status, basis=basis,
                    card_region=card_region, structure_region=None, result_line_region=result_line_region,
                    card_region_sha256=card_region_sha256, candidate_structure_ids=local_candidates or candidate_structure_ids,
                    refs=refs, reason="MISSING_DECLARED_SCOPE_CARD_RESULT_LINE_FIELDS" if not segments else "LOCAL_CARD_GEOMETRY_NOT_ONE_TO_ONE",
                )
            structure_id = local_candidates[0]
            structure_region = segments[structure_id]["bbox"]
            basis.append("CARD_SEARCH_BAND_SEGMENT_ONE_TO_ONE")

        segment = segments.get(structure_id)
        if segment is not None:
            if segment["figure_id"] != figure_id:
                return cls._unresolved(
                    document_id=document_id, card_id=card_id, figure_id=figure_id, structure_id=structure_id,
                    line_id=line_id, label=label, source_status=source_status, basis=basis,
                    card_region=card_region, structure_region=structure_region, result_line_region=result_line_region,
                    card_region_sha256=card_region_sha256, candidate_structure_ids=candidate_structure_ids,
                    refs=refs, reason="STRUCTURE_SEGMENT_FIGURE_CONFLICT",
                )
            if structure_region is not None and not _same_box(structure_region, segment["bbox"]):
                return cls._unresolved(
                    document_id=document_id, card_id=card_id, figure_id=figure_id, structure_id=structure_id,
                    line_id=line_id, label=label, source_status=source_status, basis=basis,
                    card_region=card_region, structure_region=structure_region, result_line_region=result_line_region,
                    card_region_sha256=card_region_sha256, candidate_structure_ids=candidate_structure_ids,
                    refs=refs, reason="DECLARED_STRUCTURE_REGION_SEGMENT_CONFLICT",
                )
            if structure_region is None:
                structure_region = segment["bbox"]
                basis.append("PUBLIC_SEGMENT_GEOMETRY")
            refs = _refs(refs, segment.get("provenance_ids"))

        if structure_region is None:
            return cls._unresolved(
                document_id=document_id, card_id=card_id, figure_id=figure_id, structure_id=structure_id,
                line_id=line_id, label=label, source_status=source_status, basis=basis,
                card_region=card_region, structure_region=None, result_line_region=result_line_region,
                card_region_sha256=card_region_sha256, candidate_structure_ids=candidate_structure_ids,
                refs=refs, reason="MISSING_DECLARED_SCOPE_CARD_RESULT_LINE_FIELDS",
            )

        # Without a segment projection, retain the original narrow v2 bridge:
        # unlabeled cards can only use their already-contained geometry.
        if not segments:
            if label is None and source_status == "RESULT_LINE_UNRESOLVED" and _contains(card_region, structure_region) and _contains(card_region, result_line_region):
                geometry_ref = "scope-card-result-geometry-v2-" + sha256_value({
                    "scope_card_id": card_id, "card_region": card_region,
                    "structure_object_id": structure_id, "structure_region": structure_region,
                    "result_line_id": line_id, "result_line_region": result_line_region,
                })[:24]
                refs = _refs(refs, [geometry_ref])
                basis.extend(["CARD_GEOMETRY_ONE_TO_ONE", "NULLABLE_LABEL_NO_INFERENCE"])
                return cls._bound(document_id, card_id, figure_id, structure_id, line_id, label, source_status, basis, card_region, structure_region, result_line_region, card_region_sha256, candidate_structure_ids, refs)
            return cls._unresolved(
                document_id=document_id, card_id=card_id, figure_id=figure_id, structure_id=structure_id,
                line_id=line_id, label=label, source_status=source_status, basis=basis,
                card_region=card_region, structure_region=structure_region, result_line_region=result_line_region,
                card_region_sha256=card_region_sha256, candidate_structure_ids=candidate_structure_ids,
                refs=refs, reason="CARD_GEOMETRY_CONSISTENCY_REQUIRED",
            )

        # Prefer a valid source card/search band.  If the old global grid cut
        # one endpoint out of that card, use the exact union of the declared
        # structure and result line instead.  The rebuilt box is accepted only
        # when exactly one pre-existing candidate segment is wholly contained.
        declared_geometry_valid = _contains(source_card_region, structure_region) and _contains(source_card_region, result_line_region)
        if declared_geometry_valid:
            container = search_band or source_card_region
            local_candidates = cls._segment_candidates(candidate_ids=candidate_structure_ids, figure_id=figure_id, segments=segments, container=container)
            if local_candidates == [structure_id]:
                card_region = source_card_region
                basis.append("CARD_SEARCH_BAND_SEGMENT_ONE_TO_ONE" if search_band is not None else "CARD_REGION_SEGMENT_ONE_TO_ONE")
            elif search_band is not None and cls._segment_candidates(
                candidate_ids=candidate_structure_ids, figure_id=figure_id, segments=segments, container=source_card_region,
            ) == [structure_id]:
                # The source card is self-consistent and isolates one segment,
                # but its derived search band cut that same segment out.  The
                # v2 resolver may use the complete declared card cell, never
                # an expanded or nearest-neighbour replacement.
                local_candidates = [structure_id]
                card_region = source_card_region
                basis.append("CARD_REGION_SEGMENT_ONE_TO_ONE")
            else:
                return cls._unresolved(
                    document_id=document_id, card_id=card_id, figure_id=figure_id, structure_id=structure_id,
                    line_id=line_id, label=label, source_status=source_status,
                    basis=[*basis, "DECLARED_CARD_SEGMENT_CONFLICT"], card_region=source_card_region,
                    structure_region=structure_region, result_line_region=result_line_region,
                    card_region_sha256=card_region_sha256, candidate_structure_ids=local_candidates,
                    refs=refs, reason="LOCAL_CARD_GEOMETRY_NOT_ONE_TO_ONE",
                )
        else:
            card_region = _union(structure_region, result_line_region)
            local_candidates = cls._segment_candidates(candidate_ids=candidate_structure_ids, figure_id=figure_id, segments=segments, container=card_region)
            if local_candidates != [structure_id]:
                return cls._unresolved(
                    document_id=document_id, card_id=card_id, figure_id=figure_id, structure_id=structure_id,
                    line_id=line_id, label=label, source_status=source_status,
                    basis=[*basis, "CARD_REGION_REBUILD_CONFLICT"], card_region=card_region,
                    structure_region=structure_region, result_line_region=result_line_region,
                    card_region_sha256=None, candidate_structure_ids=local_candidates,
                    refs=refs, reason="LOCAL_CARD_GEOMETRY_NOT_ONE_TO_ONE",
                )
            card_region_sha256 = sha256_value({
                "scope_card_id": card_id, "structure_object_id": structure_id,
                "result_line_id": line_id, "card_region": card_region,
            })
            basis.append("CARD_REGION_REBUILT_FROM_DECLARED_STRUCTURE_AND_RESULT_LINE")

        geometry_ref = "scope-card-result-geometry-v2-" + sha256_value({
            "scope_card_id": card_id, "card_region": card_region, "structure_object_id": structure_id,
            "result_line_id": line_id, "local_candidate_structure_ids": local_candidates,
        })[:24]
        refs = _refs(refs, [geometry_ref])
        basis.extend(["CARD_GEOMETRY_ONE_TO_ONE", "LABEL_NOT_USED_FOR_IDENTITY"] if label is not None else ["CARD_GEOMETRY_ONE_TO_ONE", "NULLABLE_LABEL_NO_INFERENCE"])
        return cls._bound(document_id, card_id, figure_id, structure_id, line_id, label, source_status, basis, card_region, structure_region, result_line_region, card_region_sha256, local_candidates, refs)

    @staticmethod
    def _bound(
        document_id: str,
        card_id: str,
        figure_id: str,
        structure_id: str,
        line_id: str,
        label: str | None,
        source_status: str | None,
        basis: list[str],
        card_region: list[float] | None,
        structure_region: list[float] | None,
        result_line_region: list[float] | None,
        card_region_sha256: str | None,
        candidate_structure_ids: list[str],
        refs: list[str],
    ) -> dict[str, Any]:
        binding_id = "scope-card-result-binding-v2-" + sha256_value({
            "document_id": document_id, "scope_card_id": card_id, "structure_object_id": structure_id,
            "result_line_id": line_id, "source_mapping_status": source_status,
        })[:24]
        return {
            "binding_id": binding_id, "document_id": document_id, "scope_card_id": card_id,
            "figure_id": figure_id, "structure_object_id": structure_id, "result_line_id": line_id,
            "label": label, "source_mapping_status": source_status, "status": "RESULT_LINE_BOUND",
            "binding_basis": list(dict.fromkeys(basis)), "card_region": card_region,
            "structure_region": structure_region, "result_line_region": result_line_region,
            "card_region_sha256": card_region_sha256, "candidate_structure_ids": candidate_structure_ids,
            "evidence_refs": refs, "reason": None,
        }

    @staticmethod
    def _apply_one_to_one_conflicts(records: list[dict[str, Any]]) -> None:
        # Only records that would otherwise be accepted participate in the
        # automatic decision.  An unresolved legacy card cannot poison a
        # separate valid candidate merely because its broad candidate list has
        # overlapping entries.
        accepted = [row for row in records if row["status"] == "RESULT_LINE_BOUND"]
        def duplicate(field: str) -> set[str]:
            counts = Counter(row[field] for row in accepted if isinstance(row.get(field), str) and row[field])
            return {value for value, count in counts.items() if count > 1}
        duplicate_structure_ids, duplicate_line_ids = (duplicate(field) for field in ("structure_object_id", "result_line_id"))
        token_counts = Counter(
            token for row in accepted for token in row["evidence_refs"]
            if token.startswith("result-token-") or token.startswith("roi-") or token.startswith("crop-")
        )
        duplicate_tokens = {token for token, count in token_counts.items() if count > 1}
        for row in accepted:
            conflict = (
                row.get("structure_object_id") in duplicate_structure_ids
                or row.get("result_line_id") in duplicate_line_ids
                or any(token in duplicate_tokens for token in row["evidence_refs"])
            )
            if conflict:
                row["status"] = "STRUCTURE_RESULT_BINDING_UNRESOLVED"
                row["reason"] = "ONE_TO_ONE_RESOURCE_CONFLICT"
                row["binding_basis"] = [*row["binding_basis"], "CONFLICT_REQUIRES_REVIEW"]

    @staticmethod
    def _provenance(row: dict[str, Any], cards_path: Path, segments_path: Path | None) -> dict[str, Any]:
        source_refs = [str(cards_path)]
        if segments_path is not None and any(
            item in row.get("binding_basis", [])
            for item in ("CARD_SEARCH_BAND_SEGMENT_ONE_TO_ONE", "CARD_REGION_REBUILT_FROM_DECLARED_STRUCTURE_AND_RESULT_LINE")
        ):
            source_refs.append(str(segments_path))
        return {
            "evidence_id": f"scope-card-result-binding-v2-{sha256_value(row['binding_id'])[:16]}",
            "producer": "scope_card_result_binding_resolver_v2",
            "source_type": "DECLARED_SCOPE_CARD_GEOMETRY_AND_RESULT_LINE_EVIDENCE",
            "source_ref": "|".join(source_refs),
            "source_hash": sha256_value({"binding_id": row["binding_id"], "evidence_refs": row["evidence_refs"]}),
            "page": None, "bbox": row["card_region"],
            "field_paths": ["data.bindings", "data.unresolved_bindings"],
            "notes": "Only existing ScopeCard fields and, when supplied, public segment bbox geometry were checked. No label, structure, result value, or release state was created by this resolver.",
        }
