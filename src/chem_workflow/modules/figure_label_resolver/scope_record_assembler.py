"""Evidence-bounded Scope-card assembly from Figure-wide result text lines.

This module intentionally knows no paper, compound prefix, grid dimensions, or
expected instance count.  It turns an observed OCR result line into small
evidence objects, then uses a global one-to-one assignment to associate those
objects with independently detected structure regions.  A printed result line
can request a detector recapture; it can never fabricate a structure.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import math
import re
import statistics
from typing import Any

from chem_workflow.io import sha256_value

from chem_workflow.modules.figure_label_resolver.general import bbox, center, hungarian_min_cost, intersects, iou, normalise_label


_PERCENT = re.compile(r">?\s*\d+(?:\.\d+)?\s*%")
_RATIO = re.compile(r"\b\d+\s*:\s*\d+\b")
_FOOTNOTE = re.compile(r"\[\s*([A-Za-z0-9]+)\s*\]")
_WORD = re.compile(r"[A-Za-z][A-Za-z.]*")
_SELECTIVITY = re.compile(r"(?:\be\.?e\.?\b|\bd\.?r\.?\b|\be\.?r\.?\b|\br\.?r\.?\b)", re.I)
_RESULT_KEYWORD = re.compile(r"(?:\byield\b|\be\.?e\.?\b|\bd\.?r\.?\b|\be\.?r\.?\b|\br\.?r\.?\b)", re.I)
_TOKEN = re.compile(r"\[[A-Za-z0-9]+\]|>?\s*\d+(?:\.\d+)?\s*%|\b\d+\s*:\s*\d+\b|[A-Za-z0-9][A-Za-z0-9'()\-]{0,31}")
_FOOTNOTE_CONTINUATION = re.compile(
    r"^(?:e\.?e\.?|d\.?r\.?|e\.?r\.?|r\.?r\.?)\s*(?:[\[\(\{lI1]\s*)?(?P<marker>[A-Za-z0-9]{1,3})\s*[\]\)\}]$",
    re.I,
)


@dataclass(frozen=True)
class ScopeRecordAssembly:
    lines: list[dict[str, Any]]
    tokens: list[dict[str, Any]]
    census: list[dict[str, Any]]
    card_regions: list[dict[str, Any]]
    cards: list[dict[str, Any]]
    mappings: list[dict[str, Any]]
    unresolved: list[dict[str, Any]]
    redetection_tasks: list[dict[str, Any]]


def _box_for_span(line_box: tuple[float, float, float, float], text: str, start: int, end: int) -> list[float]:
    """Make an explicit proportional token box from the observed line bbox.

    EasyOCR can emit one word-level bbox for an unspaced result line.  The
    derived box is retained with ``LINE_PROPORTIONAL`` provenance and is never
    promoted over an independently observed text box.
    """

    length = max(len(text), 1)
    x0 = line_box[0] + (line_box[2] - line_box[0]) * start / length
    x1 = line_box[0] + (line_box[2] - line_box[0]) * end / length
    return [round(x0, 4), round(line_box[1], 4), round(x1, 4), round(line_box[3], 4)]


def _metric_kind(text: str, start: int, end: int, match: re.Match[str]) -> str:
    near = text[max(0, start - 4): min(len(text), end + 12)]
    selection = _SELECTIVITY.search(near)
    if selection:
        normal = selection.group(0).casefold().replace(".", "")
        return {"ee": "ee_token", "dr": "dr_token", "er": "er_token", "rr": "rr_token"}.get(normal, "unknown_result_token")
    if match.group(0).strip().endswith("%"):
        return "yield_token"
    return "unknown_result_token"


def _number(value: str) -> float | None:
    match = re.search(r"\d+(?:\.\d+)?", value)
    return float(match.group(0)) if match else None


def _line_source(candidate: dict[str, Any]) -> str:
    return str(candidate.get("source") or "GLOBAL_FIGURE_OCR")


class ScopeRecordAssembler:
    """Build result-line tokens and Scope cards from Figure-wide observations."""

    def result_lines(self, *, figure_id: str, page_number: int, candidates: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        lines: list[dict[str, Any]] = []
        tokens: list[dict[str, Any]] = []
        standalone_labels: list[dict[str, Any]] = []
        for candidate in candidates:
            raw = str(candidate.get("raw_text") or "").strip()
            candidate_box = bbox(candidate.get("bbox"))
            normalized, _ = normalise_label(raw)
            if candidate_box is not None and normalized is not None and not _RESULT_KEYWORD.search(raw) and not _PERCENT.search(raw) and not _RATIO.search(raw):
                standalone_labels.append({"raw_text": raw, "normalized_text": normalized, "bbox": candidate_box, "confidence": float(candidate.get("confidence", 0.0)), "source": _line_source(candidate), "preprocess_variant": str(candidate.get("preprocess_variant") or "GLOBAL_MASKED_RGB"), "image_sha256": str(candidate.get("roi_sha256") or "")})
        for candidate in sorted(candidates, key=lambda row: (float(row["bbox"][1]), float(row["bbox"][0]), str(row["raw_text"]))):
            raw = str(candidate.get("raw_text") or "").strip()
            line_box = bbox(candidate.get("bbox"))
            if not raw or line_box is None:
                continue
            percent = list(_PERCENT.finditer(raw))
            ratios = list(_RATIO.finditer(raw))
            has_result = bool(percent or ratios or _RESULT_KEYWORD.search(raw) or _FOOTNOTE_CONTINUATION.fullmatch(raw))
            if not has_result:
                continue
            # A raw result line may have no whitespace (e.g. OCR output such
            # as ``A1295%yield``).  The first observed metric bounds the
            # leading identifier candidate without a sequence assumption.
            first_metric = min([*percent, *ratios], key=lambda item: item.start(), default=None)
            prefix_end = first_metric.start() if first_metric is not None else 0
            prefix = raw[:prefix_end].strip(" \t,;:/.-")
            normalized, rule = normalise_label(prefix) if prefix else (None, "RESULT_LINE_LABEL_ABSENT")
            standalone_label: dict[str, Any] | None = None
            if normalized is None:
                # A detector may split ``2a`` and ``95% yield`` into two
                # adjacent word boxes.  Join only same-baseline, visibly
                # separate observations; this is text evidence, not sequence
                # completion or a structure-neighbour guess.
                line_cy = center(line_box)[1]
                candidates_on_baseline = [
                    item for item in standalone_labels
                    if abs(center(item["bbox"])[1] - line_cy) <= max(line_box[3] - line_box[1], item["bbox"][3] - item["bbox"][1])
                    and item["bbox"][2] <= line_box[0]
                ]
                if candidates_on_baseline:
                    standalone_label = min(candidates_on_baseline, key=lambda item: (line_box[0] - item["bbox"][2], -float(item["confidence"]), item["normalized_text"]))
                    # The allowable gap scales with the observed result-line
                    # width, not a fixed Figure or structure expansion.
                    if line_box[0] - standalone_label["bbox"][2] <= max(line_box[2] - line_box[0], (line_box[3] - line_box[1]) * 2):
                        prefix, normalized, rule = str(standalone_label["raw_text"]), str(standalone_label["normalized_text"]), "STANDALONE_LABEL_ON_RESULT_BASELINE"
                    else:
                        standalone_label = None
            line_id = f"result-line-{sha256_value({'figure': figure_id, 'bbox': line_box, 'raw': raw})[:16]}"
            confidence = float(candidate.get("confidence", 0.0))
            evidence_ref = f"{line_id}:ocr"
            line = {
                "line_id": line_id, "figure_id": figure_id, "page_number": page_number, "raw_text": raw,
                "bbox": [round(value, 4) for value in line_box], "coordinate_system": "FIGURE_IMAGE_PX_TOP_LEFT",
                # A result-like line is an instance-line observation even if
                # its compound token is unresolved.  It may create an
                # explicitly blocked card, never a formal mapping.
                "line_type": "INSTANCE_RESULT_LINE",
                "ocr_confidence": round(max(0.0, min(1.0, confidence)), 6), "preprocess_variant": str(candidate.get("preprocess_variant") or "GLOBAL_MASKED_RGB"),
                "source": _line_source(candidate), "image_sha256": str(candidate.get("roi_sha256") or ""),
                "evidence_refs": [evidence_ref], "token_ids": [], "compound_label": normalized,
                "label_rule": rule,
            }
            lines.append(line)

            token_rows: list[tuple[int, int, str, str, tuple[float, float, float, float] | None]] = []
            if normalized is not None:
                token_rows.append((0, max(prefix_end, len(prefix)), prefix, "compound_label_token", standalone_label["bbox"] if standalone_label is not None else None))
            consumed: list[tuple[int, int]] = []
            all_metric_starts = sorted([item.start() for item in [*percent, *ratios]])
            yield_seen = False
            for match in percent:
                next_start = next((value for value in all_metric_starts if value > match.start()), len(raw))
                following = raw[match.end():next_start]
                selection = _SELECTIVITY.search(following)
                if selection is not None:
                    kind = {"ee": "ee_token", "dr": "dr_token", "er": "er_token", "rr": "rr_token"}.get(selection.group(0).casefold().replace(".", ""), "unknown_result_token")
                elif "yield" in following.casefold() or not yield_seen:
                    kind, yield_seen = "yield_token", True
                else:
                    kind = "unknown_result_token"
                token_rows.append((match.start(), match.end(), match.group(0), kind, None))
                consumed.append((match.start(), match.end()))
            for match in ratios:
                near = raw[max(0, match.start() - 4): min(len(raw), match.end() + 12)]
                kind_match = _SELECTIVITY.search(near)
                kind = "unknown_result_token" if kind_match is None else {"dr": "dr_token", "er": "er_token", "rr": "rr_token"}.get(kind_match.group(0).casefold().replace(".", ""), "unknown_result_token")
                token_rows.append((match.start(), match.end(), match.group(0), kind, None))
                consumed.append((match.start(), match.end()))
            for match in _FOOTNOTE.finditer(raw):
                token_rows.append((match.start(), match.end(), match.group(0), "footnote_token", None))
                consumed.append((match.start(), match.end()))
            for match in _WORD.finditer(raw):
                if any(match.start() >= left and match.end() <= right for left, right in consumed):
                    continue
                if match.group(0).casefold().replace(".", "") in {"yield", "ee", "dr", "er", "rr"}:
                    token_rows.append((match.start(), match.end(), match.group(0), "unknown_result_token", None))
            for index, (start, end, token_raw, token_type, observed_box) in enumerate(sorted(token_rows, key=lambda item: (item[0], item[1], item[3]))):
                token_id = f"result-token-{sha256_value({'line': line_id, 'span': [start, end], 'type': token_type})[:16]}"
                token = {
                    "token_id": token_id, "parent_line_id": line_id, "figure_id": figure_id, "raw_text": token_raw,
                    "normalized_text": normalized if token_type == "compound_label_token" else token_raw.strip(),
                    "bbox": [round(value, 4) for value in observed_box] if observed_box is not None else _box_for_span(line_box, raw, start, end), "coordinate_system": "FIGURE_IMAGE_PX_TOP_LEFT",
                    "token_type": token_type, "ocr_confidence": line["ocr_confidence"], "preprocess_variant": line["preprocess_variant"],
                    "source": str(standalone_label["source"]) if observed_box is not None and standalone_label is not None else line["source"], "image_sha256": str(standalone_label["image_sha256"]) if observed_box is not None and standalone_label is not None else line["image_sha256"], "bbox_provenance": "OCR_WORD_BBOX" if observed_box is not None else "LINE_PROPORTIONAL",
                    "evidence_refs": [evidence_ref, f"{token_id}:derived-from-line"], "token_index": index,
                }
                tokens.append(token)
                line["token_ids"].append(token_id)
        self._attach_footnote_continuations(lines=lines, tokens=tokens)
        return lines, tokens

    @staticmethod
    def _footnote_marker(raw: str) -> str | None:
        """Return an observed selectivity-footnote marker, if safely shaped."""

        direct = _FOOTNOTE.fullmatch(raw.strip())
        if direct is not None:
            return direct.group(1)
        match = _FOOTNOTE_CONTINUATION.fullmatch(raw.strip())
        return match.group("marker") if match is not None else None

    @classmethod
    def _attach_footnote_continuations(cls, *, lines: list[dict[str, Any]], tokens: list[dict[str, Any]]) -> None:
        """Attach a split ``ee[a]`` tail to its one observed result record.

        OCR may isolate the right edge of a result row and turn ``ee[a]`` into
        a separate word such as ``eela)``. It is a footnote only when exactly
        one explicit, metric-bearing result record shares its baseline and
        precedes it on the same source image. The orphan remains auditable as
        ``FOOTNOTE_LINE``; no ScopeCard can be materialised from it.
        """

        for continuation in lines:
            marker = cls._footnote_marker(str(continuation.get("raw_text") or ""))
            continuation_box = bbox(continuation.get("bbox"))
            if marker is None or continuation_box is None:
                continue
            primaries: list[dict[str, Any]] = []
            for primary in lines:
                if primary is continuation or not isinstance(primary.get("compound_label"), str):
                    continue
                primary_box = bbox(primary.get("bbox"))
                if primary_box is None or not _PERCENT.search(str(primary.get("raw_text") or "")):
                    continue
                if primary.get("figure_id") != continuation.get("figure_id") or primary.get("page_number") != continuation.get("page_number"):
                    continue
                if primary.get("source") != continuation.get("source") or primary.get("image_sha256") != continuation.get("image_sha256"):
                    continue
                primary_height = primary_box[3] - primary_box[1]
                continuation_height = continuation_box[3] - continuation_box[1]
                same_baseline = abs(center(primary_box)[1] - center(continuation_box)[1]) <= max(primary_height, continuation_height)
                follows_record = center(continuation_box)[0] > center(primary_box)[0] and continuation_box[0] >= primary_box[0]
                gap = max(0.0, continuation_box[0] - primary_box[2])
                allowed_gap = max(primary_height * 2.0, (primary_box[2] - primary_box[0]) * 0.25)
                if same_baseline and follows_record and gap <= allowed_gap:
                    primaries.append(primary)
            if len(primaries) != 1:
                continue
            primary = primaries[0]
            continuation["line_type"] = "FOOTNOTE_LINE"
            token_id = f"result-token-{sha256_value({'line': primary['line_id'], 'continuation': continuation['line_id'], 'type': 'footnote_token'})[:16]}"
            evidence_refs = [*list(primary.get("evidence_refs", [])), *list(continuation.get("evidence_refs", [])), f"{token_id}:derived-from-footnote-continuation"]
            tokens.append({
                "token_id": token_id, "parent_line_id": primary["line_id"], "figure_id": primary["figure_id"],
                "raw_text": str(continuation["raw_text"]), "normalized_text": f"[{marker}]",
                "bbox": [round(value, 4) for value in continuation_box], "coordinate_system": "FIGURE_IMAGE_PX_TOP_LEFT",
                "token_type": "footnote_token", "ocr_confidence": continuation["ocr_confidence"],
                "preprocess_variant": continuation["preprocess_variant"], "source": continuation["source"],
                "image_sha256": continuation["image_sha256"], "bbox_provenance": "OCR_WORD_BBOX",
                "evidence_refs": list(dict.fromkeys(evidence_refs)), "token_index": len(primary["token_ids"]),
            })
            primary["token_ids"].append(token_id)

    @staticmethod
    def _line_classification(*, raw: str, line_box: tuple[float, float, float, float], parsed_line: dict[str, Any] | None, structures: list[dict[str, Any]], layout_objects: dict[str, dict[str, Any]], condition_boxes: list[tuple[float, float, float, float]]) -> str:
        """Classify all Figure text observations before card construction.

        The classification is intentionally evidence-local.  A text string is
        not upgraded because a sequence would look convenient elsewhere in the
        Figure.  Structure text is represented as OCR_FRAGMENT/UNKNOWN here;
        the Figure-level label classifier retains its more specific exclusion
        audit separately.
        """

        if parsed_line is not None:
            return str(parsed_line["line_type"])
        if _FOOTNOTE.fullmatch(raw.strip()):
            return "FOOTNOTE_LINE"
        if any(intersects(line_box, item) for item in condition_boxes) or _RESULT_KEYWORD.search(raw):
            return "CONDITION_LINE"
        normalized, _ = normalise_label(raw)
        if normalized is not None:
            nearest = min(structures, key=lambda row: math.dist(center(line_box), center(row["bbox"])), default=None)
            if nearest is not None and layout_objects.get(str(nearest["structure_id"]), {}).get("region_role") == "TEMPLATE":
                return "TEMPLATE_LABEL_LINE"
        compact = re.sub(r"\s+", "", raw)
        if len(compact) <= 4 or not re.search(r"[A-Za-z0-9]", compact):
            return "OCR_FRAGMENT"
        return "UNKNOWN_LINE"

    def scope_card_census(
        self,
        *,
        figure_id: str,
        candidates: list[dict[str, Any]],
        lines: list[dict[str, Any]],
        structures: list[dict[str, Any]],
        layout: dict[str, Any],
        condition_boxes: list[tuple[float, float, float, float]] = (),
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Return a full text census and suppress only evidence-identical lines.

        Repetition is not inferred from spelling alone.  Two candidate lines
        are duplicates only when their normalised content, source image, OCR
        source/parent text box and spatial footprint agree.  Identical labels
        in separate cards therefore remain independent observations.
        """

        layout_objects = {
            str(item["structure_object_id"]): item
            for item in layout.get("objects", [])
            if isinstance(item, dict) and isinstance(item.get("structure_object_id"), str)
        }
        by_observation = {
            (re.sub(r"\s+", "", str(line["raw_text"])).casefold(), tuple(line["bbox"])): line
            for line in lines
        }
        census: list[dict[str, Any]] = []
        primary_by_key: dict[tuple[str, str, str, str], dict[str, Any]] = {}
        for candidate in sorted(candidates, key=lambda row: (float(row.get("bbox", [0, 0])[1]), float(row.get("bbox", [0, 0])[0]), str(row.get("raw_text") or ""))):
            raw = str(candidate.get("raw_text") or "").strip()
            line_box = bbox(candidate.get("bbox"))
            if not raw or line_box is None:
                continue
            compact = re.sub(r"\s+", "", raw).casefold()
            parsed_line = by_observation.get((compact, tuple(round(value, 4) for value in line_box)))
            source = _line_source(candidate)
            image_sha = str(candidate.get("roi_sha256") or "")
            parent_text_box = str(candidate.get("parent_text_box_id") or candidate.get("roi_sha256") or "")
            nearest = min(structures, key=lambda row: math.dist(center(line_box), center(row["bbox"])), default=None)
            layout_row = layout_objects.get(str(nearest["structure_id"]), {}) if nearest is not None else {}
            key = (compact, image_sha, source, parent_text_box)
            line_type = self._line_classification(raw=raw, line_box=line_box, parsed_line=parsed_line, structures=structures, layout_objects=layout_objects, condition_boxes=list(condition_boxes))
            duplicate_of: str | None = None
            primary = primary_by_key.get(key)
            if primary is not None and image_sha and parent_text_box and iou(line_box, tuple(primary["bbox"])) >= 0.55 and str(primary.get("row_id")) == str(layout_row.get("row_id")) and str(primary.get("column_id")) == str(layout_row.get("column_id")):
                line_type, duplicate_of = "DUPLICATE_RESULT_LINE", str(primary["census_id"])
                if parsed_line is not None:
                    parsed_line["line_type"] = "DUPLICATE_RESULT_LINE"
            elif line_type == "INSTANCE_RESULT_LINE":
                primary_by_key[key] = {"census_id": f"census-{sha256_value({'figure': figure_id, 'bbox': line_box, 'raw': raw, 'source': source})[:16]}", "bbox": list(line_box), "row_id": layout_row.get("row_id"), "column_id": layout_row.get("column_id")}
            census_id = f"census-{sha256_value({'figure': figure_id, 'bbox': line_box, 'raw': raw, 'source': source})[:16]}"
            census.append({
                "census_id": census_id, "figure_id": figure_id, "raw_text": raw, "normalized_text": compact,
                "bbox": [round(value, 4) for value in line_box], "line_type": line_type,
                "source": source, "image_sha256": image_sha, "parent_text_box": parent_text_box or None,
                "row_id": layout_row.get("row_id"), "column_id": layout_row.get("column_id"),
                "parsed_line_id": parsed_line.get("line_id") if parsed_line is not None else None,
                "duplicate_of": duplicate_of,
                "evidence_refs": list(parsed_line.get("evidence_refs", [])) if parsed_line is not None else [f"{census_id}:ocr"],
            })
        # Lines are retained for audit but only non-duplicates can ever create
        # a ScopeCard in ``assemble``.
        return census, [line for line in lines if line.get("line_type") != "DUPLICATE_RESULT_LINE"]

    @staticmethod
    def _dominant_direction(lines: list[dict[str, Any]], structures: list[dict[str, Any]]) -> str:
        directions: Counter[str] = Counter()
        for line in lines:
            line_box = tuple(line["bbox"])
            line_center = center(line_box)
            nearest = min(structures, key=lambda item: math.dist(line_center, center(item["bbox"])), default=None)
            if nearest is None:
                continue
            sx, sy = center(nearest["bbox"])
            dx, dy = line_center[0] - sx, line_center[1] - sy
            directions["BELOW" if abs(dy) >= abs(dx) and dy >= 0 else "ABOVE" if abs(dy) >= abs(dx) else "RIGHT" if dx >= 0 else "LEFT"] += 1
        return directions.most_common(1)[0][0] if directions else "BELOW"

    @staticmethod
    def _score(*, line: dict[str, Any], structure: dict[str, Any], structures: list[dict[str, Any]], lines: list[dict[str, Any]], direction: str, layout_objects: dict[str, dict[str, Any]]) -> float:
        line_box, structure_box = tuple(line["bbox"]), structure["bbox"]
        lx, ly = center(line_box)
        sx, sy = center(structure_box)
        overlap_x = max(0.0, min(line_box[2], structure_box[2]) - max(line_box[0], structure_box[0]))
        overlap_y = max(0.0, min(line_box[3], structure_box[3]) - max(line_box[1], structure_box[1]))
        projection = overlap_x / max(1.0, min(line_box[2] - line_box[0], structure_box[2] - structure_box[0])) if direction in {"BELOW", "ABOVE"} else overlap_y / max(1.0, min(line_box[3] - line_box[1], structure_box[3] - structure_box[1]))
        axis_gap = max(0.0, line_box[1] - structure_box[3]) if direction == "BELOW" else max(0.0, structure_box[1] - line_box[3]) if direction == "ABOVE" else max(0.0, line_box[0] - structure_box[2]) if direction == "RIGHT" else max(0.0, structure_box[0] - line_box[2])
        local_scale = max(1.0, math.hypot(structure_box[2] - structure_box[0], structure_box[3] - structure_box[1]))
        proximity = max(0.0, 1.0 - axis_gap / (1.5 * local_scale))
        correct_side = (direction == "BELOW" and ly >= sy) or (direction == "ABOVE" and ly <= sy) or (direction == "RIGHT" and lx >= sx) or (direction == "LEFT" and lx <= sx)
        side = 1.0 if correct_side else 0.0
        layout = layout_objects.get(structure["structure_id"], {})
        instance = 1.0 if layout.get("region_role") == "INSTANCE" else 0.0
        blocking = 0.0
        for other in structures:
            if other["structure_id"] == structure["structure_id"]:
                continue
            ox, oy = center(other["bbox"])
            if direction in {"BELOW", "ABOVE"} and min(sy, ly) < oy < max(sy, ly) and max(0.0, min(line_box[2], other["bbox"][2]) - max(line_box[0], other["bbox"][0])) > 0:
                blocking = max(blocking, 1.0)
            if direction in {"LEFT", "RIGHT"} and min(sx, lx) < ox < max(sx, lx) and max(0.0, min(line_box[3], other["bbox"][3]) - max(line_box[1], other["bbox"][1])) > 0:
                blocking = max(blocking, 1.0)
        for other_line in lines:
            if other_line["line_id"] == line["line_id"]:
                continue
            other_box = tuple(other_line["bbox"])
            ox, oy = center(other_box)
            if direction in {"BELOW", "ABOVE"} and min(sy, ly) < oy < max(sy, ly) and max(0.0, min(line_box[2], other_box[2]) - max(line_box[0], other_box[0])) > 0:
                blocking = max(blocking, 1.0)
            if direction in {"LEFT", "RIGHT"} and min(sx, lx) < ox < max(sx, lx) and max(0.0, min(line_box[3], other_box[3]) - max(line_box[1], other_box[1])) > 0:
                blocking = max(blocking, 1.0)
        return max(0.0, min(1.0, 0.50 * projection + 0.27 * proximity + 0.13 * side + 0.10 * instance - 0.30 * blocking))

    @staticmethod
    def _card_regions(
        *,
        figure_id: str,
        lines: list[dict[str, Any]],
        structures: list[dict[str, Any]],
        layout_objects: dict[str, dict[str, Any]],
        direction: str,
        figure_size: tuple[int, int] | None,
        exclusion_regions: list[tuple[float, float, float, float]],
    ) -> list[dict[str, Any]]:
        """Build layout-cell card regions with an explicit structure band.

        Result lines are anchors, not four-sided crop definitions.  The cell
        is first constrained by structure centres, row/column layout and the
        Figure boundary; text mid-lines are only a final tie-breaker.  This
        prevents neighbouring result text from compressing a molecular search
        area into a strip while retaining a completely data-driven layout.
        """

        width, height = figure_size or (
            max([*(item["bbox"][2] for item in lines), *(item["bbox"][2] for item in structures)], default=1.0),
            max([*(item["bbox"][3] for item in lines), *(item["bbox"][3] for item in structures)], default=1.0),
        )
        figure_box = (0.0, 0.0, float(width), float(height))
        structure_widths = [item["bbox"][2] - item["bbox"][0] for item in structures]
        structure_heights = [item["bbox"][3] - item["bbox"][1] for item in structures]
        line_widths = [item["bbox"][2] - item["bbox"][0] for item in lines]
        line_heights = [item["bbox"][3] - item["bbox"][1] for item in lines]
        median_structure_width = statistics.median(structure_widths) if structure_widths else statistics.median(line_widths) if line_widths else float(width)
        median_structure_height = statistics.median(structure_heights) if structure_heights else statistics.median(line_heights) if line_heights else float(height)

        def clipped(value: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
            return (
                max(figure_box[0], value[0]), max(figure_box[1], value[1]),
                min(figure_box[2], value[2]), min(figure_box[3], value[3]),
            )

        def layout_value(structure: dict[str, Any], key: str) -> str | None:
            value = layout_objects.get(str(structure["structure_id"]), {}).get(key)
            return str(value) if value is not None else None

        def directional_distance(line_box: tuple[float, float, float, float], structure_box: tuple[float, float, float, float]) -> tuple[int, float, float]:
            """Prefer structures on the expected side without assigning them."""
            lx, ly = center(line_box)
            sx, sy = center(structure_box)
            if direction == "BELOW":
                return (0 if sy <= ly else 1, max(0.0, line_box[1] - structure_box[3]), abs(lx - sx))
            if direction == "ABOVE":
                return (0 if sy >= ly else 1, max(0.0, structure_box[1] - line_box[3]), abs(lx - sx))
            if direction == "RIGHT":
                return (0 if sx <= lx else 1, max(0.0, line_box[0] - structure_box[2]), abs(ly - sy))
            return (0 if sx >= lx else 1, max(0.0, structure_box[0] - line_box[2]), abs(ly - sy))

        def midpoint_bounds(values: list[float], value: float, lower: float, upper: float) -> tuple[float, float]:
            left = [item for item in values if item < value]
            right = [item for item in values if item > value]
            return (
                lower if not left else (max(left) + value) / 2.0,
                upper if not right else (min(right) + value) / 2.0,
            )

        records: list[dict[str, Any]] = []
        for line in lines:
            line_id = str(line["line_id"])
            line_box = tuple(line["bbox"])
            anchor = min(structures, key=lambda item: directional_distance(line_box, tuple(item["bbox"])), default=None)
            anchor_row = layout_value(anchor, "row_id") if anchor is not None else None
            anchor_column = layout_value(anchor, "column_id") if anchor is not None else None
            row_structures = [item for item in structures if anchor_row is not None and layout_value(item, "row_id") == anchor_row]
            if not row_structures:
                row_structures = list(structures)
            column_structures = [item for item in row_structures if anchor_column is not None and layout_value(item, "column_id") == anchor_column]
            if not column_structures and anchor is not None:
                column_structures = [anchor]
            cell_anchor = min(column_structures or row_structures, key=lambda item: directional_distance(line_box, tuple(item["bbox"])), default=None)
            cx, cy = center(tuple(cell_anchor["bbox"])) if cell_anchor is not None else center(line_box)
            if direction in {"BELOW", "ABOVE"}:
                row_centres = sorted(center(tuple(item["bbox"]))[0] for item in row_structures)
                left, right = midpoint_bounds(row_centres, cx, 0.0, float(width))
                if not row_centres:
                    left, right = max(0.0, cx - median_structure_width / 2.0), min(float(width), cx + median_structure_width / 2.0)
                if direction == "BELOW":
                    search_bottom = min(float(height), line_box[1])
                    top_candidates = [item["bbox"][1] for item in column_structures if item["bbox"][1] < search_bottom]
                    search_top = min(top_candidates) if top_candidates else max(0.0, search_bottom - median_structure_height)
                    search_band = clipped((left, search_top, right, search_bottom))
                    region = clipped((left, search_top, right, max(search_bottom, line_box[3])))
                else:
                    search_top = max(0.0, line_box[3])
                    bottom_candidates = [item["bbox"][3] for item in column_structures if item["bbox"][3] > search_top]
                    search_bottom = max(bottom_candidates) if bottom_candidates else min(float(height), search_top + median_structure_height)
                    search_band = clipped((left, search_top, right, search_bottom))
                    region = clipped((left, min(line_box[1], search_top), right, search_bottom))
            else:
                row_centres = sorted(center(tuple(item["bbox"]))[1] for item in row_structures)
                top, bottom = midpoint_bounds(row_centres, cy, 0.0, float(height))
                if direction == "RIGHT":
                    search_right = min(float(width), line_box[0])
                    left_candidates = [item["bbox"][0] for item in column_structures if item["bbox"][0] < search_right]
                    search_left = min(left_candidates) if left_candidates else max(0.0, search_right - median_structure_width)
                    search_band = clipped((search_left, top, search_right, bottom))
                    region = clipped((search_left, top, max(search_right, line_box[2]), bottom))
                else:
                    search_left = max(0.0, line_box[2])
                    right_candidates = [item["bbox"][2] for item in column_structures if item["bbox"][2] > search_left]
                    search_right = max(right_candidates) if right_candidates else min(float(width), search_left + median_structure_width)
                    search_band = clipped((search_left, top, search_right, bottom))
                    region = clipped((min(line_box[0], search_left), top, search_right, bottom))
            other_lines = [item for item in lines if item["line_id"] != line_id]
            nearest_x = min((abs(center(tuple(item["bbox"]))[0] - center(line_box)[0]) for item in other_lines), default=float("inf"))
            nearest_y = min((abs(center(tuple(item["bbox"]))[1] - center(line_box)[1]) for item in other_lines), default=float("inf"))
            neighbours = [
                str(other["line_id"]) for other in other_lines
                if abs(center(tuple(other["bbox"]))[0] - center(line_box)[0]) == nearest_x
                or abs(center(tuple(other["bbox"]))[1] - center(line_box)[1]) == nearest_y
            ]
            overlap_sources = [list(box) for box in exclusion_regions if intersects(region, box)]
            region_id = f"scope-card-region-{sha256_value({'figure': figure_id, 'line': line_id, 'bbox': region})[:16]}"
            records.append({
                "card_region_id": region_id, "figure_id": figure_id, "result_line_id": line_id,
                "bbox": [round(value, 4) for value in region], "structure_search_band": [round(value, 4) for value in search_band], "result_line_region": [round(value, 4) for value in line_box],
                "coordinate_system": "FIGURE_IMAGE_PX_TOP_LEFT",
                "generation_basis": {
                    "direction": direction, "primary_boundaries": ["ROW_COLUMN_LAYOUT", "STRUCTURE_CENTRE_MIDPOINT", "FIGURE_BOUNDARY"],
                    "result_line_role": "ANCHOR_NOT_CARD_BOUNDARY", "anchor_structure_id": str(cell_anchor["structure_id"]) if cell_anchor is not None else None,
                    "anchor_row_id": anchor_row, "anchor_column_id": anchor_column,
                    "median_structure_width": median_structure_width, "median_structure_height": median_structure_height,
                },
                "neighboring_result_line_ids": sorted(set(neighbours)),
                "overlap_status": "EXCLUSION_OVERLAP" if overlap_sources else "NO_EXCLUSION_OVERLAP",
                "overlap_exclusion_bboxes": overlap_sources,
                "region_sha256": sha256_value({"figure": figure_id, "bbox": region, "line": line_id, "search_band": search_band}),
            })
        return records

    @staticmethod
    def _missing_task(*, line: dict[str, Any], card_region: dict[str, Any], direction: str, figure_image_path: str, figure_image_sha256: str) -> dict[str, Any]:
        task_id = f"structure-redetect-{sha256_value({'line': line['line_id'], 'region': card_region['bbox']})[:16]}"
        return {
            "task_id": task_id, "figure_id": line["figure_id"], "result_line_id": line["line_id"],
            "card_region_id": card_region["card_region_id"], "card_region": list(card_region["bbox"]),
            "search_direction": direction, "source_figure_path": figure_image_path,
            "source_figure_sha256": figure_image_sha256, "status": "STRUCTURE_MISSING_REVIEW_REQUIRED",
            "requires_real_structure_detector": True, "requires_crop_qc": True,
            "release_to_scope": False, "release_to_graph": False, "release_to_csv": False,
            "evidence_refs": list(line["evidence_refs"]),
        }

    def assemble(self, *, figure_id: str, figure_image_path: str, figure_image_sha256: str, lines: list[dict[str, Any]], tokens: list[dict[str, Any]], structures: list[dict[str, Any]], layout: dict[str, Any], min_score: float, min_margin: float, census: list[dict[str, Any]] | None = None, figure_size: tuple[int, int] | None = None, exclusion_regions: list[tuple[float, float, float, float]] = ()) -> ScopeRecordAssembly:
        layout_objects = {str(item["structure_object_id"]): item for item in layout.get("objects", []) if isinstance(item, dict) and isinstance(item.get("structure_object_id"), str)}
        instance_structures = [item for item in structures if layout_objects.get(item["structure_id"], {}).get("region_role") == "INSTANCE"]
        template_structures = [item for item in structures if layout_objects.get(item["structure_id"], {}).get("region_role") == "TEMPLATE"]
        for line in lines:
            line_center = center(tuple(line["bbox"]))
            nearest_template = min((math.dist(line_center, center(item["bbox"])) for item in template_structures), default=float("inf"))
            nearest_instance = min((math.dist(line_center, center(item["bbox"])) for item in instance_structures), default=float("inf"))
            if instance_structures and nearest_template < float("inf") and nearest_template <= nearest_instance:
                # Top-level formula annotations must never enter the repeated
                # substrate-scope card matcher merely because they carry a
                # percentage-like condition or textual artefact.
                line["line_type"] = "TEMPLATE_LABEL_LINE"
        # The census is authoritative: no line category other than a surviving
        # INSTANCE_RESULT_LINE may ever create a ScopeCard.
        instance_lines = [item for item in lines if item["line_type"] == "INSTANCE_RESULT_LINE"]
        direction = self._dominant_direction(instance_lines, instance_structures)
        card_regions = self._card_regions(figure_id=figure_id, lines=instance_lines, structures=instance_structures, layout_objects=layout_objects, direction=direction, figure_size=figure_size, exclusion_regions=list(exclusion_regions))
        region_by_line = {str(item["result_line_id"]): item for item in card_regions}
        scores = [[self._score(line=line, structure=structure, structures=instance_structures, lines=instance_lines, direction=direction, layout_objects=layout_objects) for structure in instance_structures] for line in instance_lines]
        costs = [[1.0 - score for score in row] + [0.61 if dummy == index else 1.0 for dummy in range(len(instance_lines))] for index, row in enumerate(scores)]
        assignments = hungarian_min_cost(costs) if instance_lines else []
        tokens_by_line: dict[str, list[dict[str, Any]]] = {}
        for token in tokens:
            tokens_by_line.setdefault(str(token["parent_line_id"]), []).append(token)
        labels = Counter(str(line["compound_label"]) for line in instance_lines if isinstance(line.get("compound_label"), str))
        cards: list[dict[str, Any]] = []
        mappings: list[dict[str, Any]] = []
        unresolved: list[dict[str, Any]] = []
        tasks: list[dict[str, Any]] = []
        assigned_structures: set[str] = set()
        for index, line in enumerate(instance_lines):
            row_scores = scores[index]
            ordered = sorted(enumerate(row_scores), key=lambda item: (-item[1], instance_structures[item[0]]["structure_id"]))
            chosen_index = assignments[index] if index < len(assignments) else -1
            chosen = instance_structures[chosen_index] if 0 <= chosen_index < len(instance_structures) else None
            chosen_score = row_scores[chosen_index] if chosen is not None else 0.0
            margin = chosen_score - ordered[1][1] if chosen is not None and len(ordered) > 1 else None
            label_token = next((item for item in tokens_by_line.get(line["line_id"], []) if item["token_type"] == "compound_label_token"), None)
            metric_values: dict[str, float | None] = {"yield": None, "ee": None, "dr": None, "er": None, "rr": None}
            footnotes: list[str] = []
            for token in tokens_by_line.get(line["line_id"], []):
                if token["token_type"] == "footnote_token":
                    footnotes.append(str(token.get("normalized_text") or token["raw_text"]).strip("[] "))
                elif token["token_type"] == "yield_token":
                    metric_values["yield"] = _number(str(token["raw_text"]))
                elif token["token_type"] in {"ee_token", "dr_token", "er_token", "rr_token"}:
                    metric_values[str(token["token_type"]).replace("_token", "")] = _number(str(token["raw_text"]))
            duplicate = isinstance(line.get("compound_label"), str) and labels[str(line["compound_label"])] > 1
            candidate_ids = [instance_structures[position]["structure_id"] for position, _ in ordered]
            if line.get("compound_label") is None or label_token is None:
                status, reason = "RESULT_LINE_UNRESOLVED", "RESULT_LINE_HAS_NO_EXPLICIT_COMPOUND_LABEL"
            elif duplicate:
                status, reason = "LABEL_CONFLICT", "DUPLICATE_RESULT_LINE_LABEL"
            elif chosen is None:
                status, reason = "STRUCTURE_MISSING", "NO_STRUCTURE_FOR_RESULT_LINE"
            elif chosen_score < min_score or (margin is not None and margin < min_margin):
                status, reason = "INSTANCE_REVIEW_REQUIRED", "GLOBAL_RESULT_LINE_MATCH_NOT_UNIQUE"
            elif bool(chosen.get("redetected_pending_qc")):
                status, reason = "INSTANCE_REVIEW_REQUIRED", "REDETECTED_STRUCTURE_REQUIRES_CROP_QC"
            else:
                status, reason = "INSTANCE_CONFIRMED", "UNIQUE_RESULT_LINE_STRUCTURE_BINDING"
                assigned_structures.add(chosen["structure_id"])
            card_id = f"scope-card-{sha256_value({'figure': figure_id, 'line': line['line_id'], 'structure': chosen['structure_id'] if chosen else None})[:16]}"
            card_region = region_by_line[str(line["line_id"])]
            card = {
                "scope_card_id": card_id, "figure_id": figure_id, "structure_object_id": chosen["structure_id"] if chosen else None,
                "result_line_id": line["line_id"], "compound_label": line.get("compound_label"), "yield": metric_values["yield"], "ee": metric_values["ee"], "dr": metric_values["dr"], "er": metric_values["er"], "rr": metric_values["rr"],
                "footnotes": sorted(set(footnotes)), "row_id": layout_objects.get(chosen["structure_id"], {}).get("row_id") if chosen else None,
                "column_id": layout_objects.get(chosen["structure_id"], {}).get("column_id") if chosen else None,
                "local_group_id": layout_objects.get(chosen["structure_id"], {}).get("local_group_id") if chosen else None,
                "structure_region": list(chosen["bbox"]) if chosen else None, "result_line_region": list(line["bbox"]), "result_metrics": metric_values,
                "matching_score": round(chosen_score, 6), "score_margin": round(max(0.0, margin), 6) if margin is not None else None,
                "candidate_structure_ids": candidate_ids, "matching_status": status, "mapping_status": status,
                "card_region_id": card_region["card_region_id"], "card_region": list(card_region["bbox"]),
                "structure_search_band": list(card_region["structure_search_band"]),
                "ready_for_structure_extraction": status == "INSTANCE_CONFIRMED",
                "release_to_scope": False, "release_to_graph": False, "release_to_csv": False,
                "evidence_refs": [*line["evidence_refs"], *(list(label_token["evidence_refs"]) if label_token else [])], "reason": reason,
            }
            cards.append(card)
            if status == "STRUCTURE_MISSING":
                task = self._missing_task(line=line, card_region=card_region, direction=direction, figure_image_path=figure_image_path, figure_image_sha256=figure_image_sha256)
                tasks.append(task)
                card["redetection_task_id"] = task["task_id"]
            if label_token is not None and line.get("compound_label") is not None:
                mapping_status = "MAPPING_CONFIRMED" if status == "INSTANCE_CONFIRMED" else "MAPPING_CONFLICT" if status == "LABEL_CONFLICT" else "MAPPING_REVIEW_REQUIRED"
                mappings.append({
                    "structure_object_id": chosen["structure_id"] if chosen else f"unresolved-{label_token['token_id']}", "label_id": label_token["token_id"], "compound_label": str(line["compound_label"]), "reaction_role": "UNKNOWN",
                    "matching_score": round(chosen_score, 6), "competing_label_ids": [], "uniqueness_status": "UNIQUE" if status == "INSTANCE_CONFIRMED" else "DUPLICATE_LABEL" if status == "LABEL_CONFLICT" else "AMBIGUOUS",
                    "mapping_status": mapping_status, "evidence_refs": list(card["evidence_refs"]), "binding_id": f"scope-card-binding-{card_id}", "figure_id": figure_id,
                    "label_observation_id": label_token["token_id"], "label_raw": label_token["raw_text"], "label_normalized": str(line["compound_label"]), "segment_id": chosen.get("segment_id") if chosen and status == "INSTANCE_CONFIRMED" else None,
                    "figure_object_id": chosen.get("figure_object_id") if chosen and status == "INSTANCE_CONFIRMED" else None,
                    "binding_candidates": [{"structure_id": instance_structures[position]["structure_id"], "segment_id": instance_structures[position].get("segment_id"), "figure_object_id": instance_structures[position].get("figure_object_id"), "score": round(score, 6), "bbox": list(instance_structures[position]["bbox"])} for position, score in ordered],
                    "binding_score": round(chosen_score, 6), "score_margin": round(max(0.0, margin), 6) if margin is not None else None,
                    "status": "GEOMETRY_CONFIRMED" if status == "INSTANCE_CONFIRMED" else "LABEL_CONFLICT" if status == "LABEL_CONFLICT" else "LABEL_UNRESOLVED",
                })
            if status != "INSTANCE_CONFIRMED":
                unresolved.append({"scope_card_id": card_id, "figure_id": figure_id, "result_line_id": line["line_id"], "status": status, "reason": reason, "candidate_structure_ids": candidate_ids})
        for structure in instance_structures:
            if structure["structure_id"] not in assigned_structures:
                unresolved.append({"figure_id": figure_id, "structure_object_id": structure["structure_id"], "status": "INSTANCE_REVIEW_REQUIRED", "reason": "NO_CONFIRMED_INSTANCE_RESULT_LINE"})
        return ScopeRecordAssembly(lines=lines, tokens=tokens, census=census or [], card_regions=card_regions, cards=cards, mappings=mappings, unresolved=unresolved, redetection_tasks=tasks)
