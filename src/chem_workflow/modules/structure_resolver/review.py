"""Bounded review-provider interfaces and non-mutating visual evidence packs."""

from __future__ import annotations

import base64
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any, Protocol

from PIL import Image, ImageDraw, ImageFont

from chem_workflow.io import load_json


AI_ACTIONS = {"SELECT_A", "SELECT_B", "BOTH_EQUIVALENT", "NEITHER_MATCHES", "AI_PROPOSED_CANDIDATE", "EVIDENCE_INSUFFICIENT"}


@dataclass(frozen=True)
class AiReviewDecision:
    action: str
    confidence: float | None
    visible_evidence: list[str]
    mismatch_locations: list[str]
    needs_second_review: bool
    needs_human_review: bool
    notes: str | None


@dataclass(frozen=True)
class BackrenderDecision:
    checks: dict[str, bool]
    stereo_unresolved: bool
    needs_human_review: bool
    notes: str | None


class AiReviewProvider(Protocol):
    def review(self, package: dict[str, Any]) -> AiReviewDecision | None: ...


class BackrenderReviewProvider(Protocol):
    def review(self, package: dict[str, Any]) -> BackrenderDecision | None: ...


class DisabledAiReviewProvider:
    def review(self, package: dict[str, Any]) -> AiReviewDecision | None:
        del package
        return None


class DisabledBackrenderReviewProvider:
    def review(self, package: dict[str, Any]) -> BackrenderDecision | None:
        del package
        return None


class JsonDecisionFileReviewProvider:
    """Reads externally produced, auditable Codex review decisions by structure ID.

    The workflow itself cannot invoke a conversational Codex instance. This
    bridge keeps that review explicitly external and prevents the Python stage
    from treating a missing file as an AI success.
    """

    def __init__(self, decision_path: Path) -> None:
        self.decision_path = decision_path.resolve()
        value = load_json(self.decision_path)
        self.rows = value.get("reviews", value) if isinstance(value, dict) else value
        if not isinstance(self.rows, list):
            raise ValueError("AI review decision file must be an array or {reviews: [...]}.")
        self.by_structure = {str(item.get("structure_id")): item for item in self.rows if isinstance(item, dict) and isinstance(item.get("structure_id"), str)}

    def review(self, package: dict[str, Any]) -> AiReviewDecision | None:
        row = self.by_structure.get(str(package["structure_id"]))
        if row is None:
            return None
        action = str(row.get("action") or "")
        if action not in AI_ACTIONS:
            raise ValueError(f"Unsupported AI review action: {action}")
        # A language model may not smuggle a third molecular graph through this
        # review channel. AI_PROPOSED_CANDIDATE is a non-structural escalation.
        if row.get("proposed_smiles") is not None:
            raise ValueError("AI review must not contain proposed_smiles.")
        confidence = row.get("confidence")
        return AiReviewDecision(
            action=action,
            confidence=float(confidence) if isinstance(confidence, (int, float)) and not isinstance(confidence, bool) and 0 <= float(confidence) <= 1 else None,
            visible_evidence=[str(item) for item in row.get("visible_evidence", []) if isinstance(item, str)],
            mismatch_locations=[str(item) for item in row.get("mismatch_locations", []) if isinstance(item, str)],
            needs_second_review=bool(row.get("needs_second_review", True)),
            needs_human_review=bool(row.get("needs_human_review", False)),
            notes=str(row["notes"])[:1000] if isinstance(row.get("notes"), str) else None,
        )


class JsonDecisionFileBackrenderProvider:
    def __init__(self, decision_path: Path) -> None:
        self.decision_path = decision_path.resolve()
        value = load_json(self.decision_path)
        self.rows = value.get("reviews", value) if isinstance(value, dict) else value
        if not isinstance(self.rows, list):
            raise ValueError("Backrender review decision file must be an array or {reviews: [...]}.")
        self.by_structure = {str(item.get("structure_id")): item for item in self.rows if isinstance(item, dict) and isinstance(item.get("structure_id"), str)}

    def review(self, package: dict[str, Any]) -> BackrenderDecision | None:
        row = self.by_structure.get(str(package["structure_id"]))
        if row is None:
            return None
        required = ["scaffold_match", "ring_system_match", "atom_elements_match", "substituent_identity_match", "substituent_position_match", "bond_order_match", "charge_match", "component_count_match", "stereo_match", "abbreviation_match", "unexplained_difference"]
        checks = row.get("checks")
        if not isinstance(checks, dict) or any(not isinstance(checks.get(key), bool) for key in required):
            raise ValueError("Backrender review requires every boolean check field.")
        return BackrenderDecision(
            checks={key: bool(checks[key]) for key in required},
            stereo_unresolved=bool(row.get("stereo_unresolved", False)),
            needs_human_review=bool(row.get("needs_human_review", False)),
            notes=str(row["notes"])[:1000] if isinstance(row.get("notes"), str) else None,
        )


def save_backrender(encoded_png: str, path: Path) -> Path:
    raw = base64.b64decode(encoded_png, validate=True)
    with Image.open(BytesIO(raw)) as image:
        image.load()
        path.parent.mkdir(parents=True, exist_ok=True)
        image.convert("RGB").save(path, format="PNG", optimize=False)
    return path.resolve()


def make_side_by_side_review(source_path: Path | None, candidate_a_path: Path | None, candidate_b_path: Path | None, target: Path) -> Path | None:
    """Create a review-only montage. It is never used as an OCSR input."""

    panels: list[tuple[str, Image.Image]] = []
    for title, path in (("Source crop", source_path), ("Candidate A", candidate_a_path), ("Candidate B", candidate_b_path)):
        if path is None or not path.is_file():
            continue
        with Image.open(path) as image:
            image.load()
            panels.append((title, image.convert("RGB")))
    if not panels:
        return None
    width, height = 420, 300
    label_height = 28
    canvas = Image.new("RGB", (width * len(panels), height + label_height), "white")
    draw = ImageDraw.Draw(canvas)
    font = ImageFont.load_default()
    for index, (title, image) in enumerate(panels):
        image.thumbnail((width - 12, height - 12))
        left = index * width + (width - image.width) // 2
        top = label_height + (height - image.height) // 2
        canvas.paste(image, (left, top))
        draw.rectangle((index * width, 0, (index + 1) * width, label_height), fill="#34495e")
        draw.text((index * width + 8, 8), title, fill="white", font=font)
    target.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(target, format="PNG", optimize=False)
    return target.resolve()
