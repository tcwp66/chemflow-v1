"""Bounded review-provider interfaces and non-mutating visual evidence packs."""

from __future__ import annotations

import base64
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any, Protocol

from PIL import Image, ImageDraw, ImageFont

from chem_workflow.io import load_json
from chem_workflow.modules.structure_resolver.ai_proposal_exchange import (
    PROTOCOL as AI_PROPOSAL_PROTOCOL,
    PROTOCOL_VERSION as AI_PROPOSAL_PROTOCOL_VERSION,
    RECEIPT_SCHEMA as AI_PROPOSAL_RECEIPT_SCHEMA,
    portable_proposal_request,
)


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
    # An AI-generated molecular graph is permitted only through the explicit
    # source-bound recovery route.  It remains a raw candidate, never a
    # release decision, and must still traverse RDKit plus independent visual
    # and stereo gates.
    proposed_smiles: str | None = None
    source_image_sha256: str | None = None
    structure_completeness: str | None = None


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
        proposed_smiles = row.get("proposed_smiles")
        source_image_sha256 = row.get("source_image_sha256")
        structure_completeness = row.get("structure_completeness")
        if action == "AI_PROPOSED_CANDIDATE":
            if not isinstance(proposed_smiles, str) or not proposed_smiles.strip() or len(proposed_smiles) > 4096:
                raise ValueError("AI_PROPOSED_CANDIDATE requires a bounded non-empty proposed_smiles string.")
            if not isinstance(source_image_sha256, str) or len(source_image_sha256) != 64:
                raise ValueError("AI_PROPOSED_CANDIDATE requires the exact 64-character source_image_sha256.")
            if structure_completeness != "CLOSED_STRUCTURE_CONFIRMED":
                raise ValueError("AI_PROPOSED_CANDIDATE requires structure_completeness=CLOSED_STRUCTURE_CONFIRMED.")
            if not row.get("needs_second_review", True):
                raise ValueError("AI_PROPOSED_CANDIDATE always requires an independent second review.")
        elif proposed_smiles is not None or source_image_sha256 is not None or structure_completeness is not None:
            raise ValueError("Only AI_PROPOSED_CANDIDATE may contain a proposed molecular graph.")
        confidence = row.get("confidence")
        return AiReviewDecision(
            action=action,
            confidence=float(confidence) if isinstance(confidence, (int, float)) and not isinstance(confidence, bool) and 0 <= float(confidence) <= 1 else None,
            visible_evidence=[str(item) for item in row.get("visible_evidence", []) if isinstance(item, str)],
            mismatch_locations=[str(item) for item in row.get("mismatch_locations", []) if isinstance(item, str)],
            needs_second_review=bool(row.get("needs_second_review", True)),
            needs_human_review=bool(row.get("needs_human_review", False)),
            notes=str(row["notes"])[:1000] if isinstance(row.get("notes"), str) else None,
            proposed_smiles=proposed_smiles.strip() if isinstance(proposed_smiles, str) else None,
            source_image_sha256=source_image_sha256,
            structure_completeness=structure_completeness,
        )


class ImportedAiVisionProposalReviewer:
    """Replay accepted proposal receipts only against their exact crop bundle.

    Unlike the legacy loose decision JSON, this provider rejects a proposal
    that is not bound to the request regenerated from the current crop and
    abbreviation registry.  It still cannot set a release flag.
    """

    def __init__(self, receipt_paths: Path | tuple[Path, ...] | list[Path]) -> None:
        paths = (receipt_paths,) if isinstance(receipt_paths, Path) else tuple(receipt_paths)
        if not paths:
            raise ValueError("At least one AI proposal receipt is required.")
        self.receipt_paths = tuple(path.resolve() for path in paths)

    def review(self, package: dict[str, Any]) -> AiReviewDecision | None:
        expected = portable_proposal_request(package)
        matches: list[dict[str, Any]] = []
        try:
            for path in self.receipt_paths:
                value = load_json(path)
                if isinstance(value, dict) and value.get("structure_id") == expected["structure_id"]:
                    matches.append(value)
        except Exception as exc:
            raise ValueError("AI proposal receipt could not be read.") from exc
        if not matches:
            return None
        if len(matches) != 1:
            raise ValueError("More than one AI proposal receipt targets this structure.")
        receipt = matches[0]
        required = {
            "receipt_schema", "protocol", "protocol_version", "status", "request_id", "bundle_sha256", "structure_id",
            "segment_id", "image_hashes", "reviewer_id", "reviewed_at", "imported_at", "response_sha256", "proposal",
        }
        if set(receipt) != required:
            raise ValueError("AI proposal receipt schema is invalid.")
        if receipt.get("receipt_schema") != AI_PROPOSAL_RECEIPT_SCHEMA or receipt.get("protocol") != AI_PROPOSAL_PROTOCOL or receipt.get("protocol_version") != AI_PROPOSAL_PROTOCOL_VERSION or receipt.get("status") != "ACCEPTED":
            raise ValueError("AI proposal receipt protocol is invalid.")
        for field in ("request_id", "bundle_sha256", "structure_id", "segment_id", "image_hashes"):
            if receipt.get(field) != expected.get(field):
                raise ValueError(f"AI proposal receipt does not bind current {field}.")
        proposal = receipt.get("proposal")
        if not isinstance(proposal, dict):
            raise ValueError("AI proposal receipt lacks its proposal object.")
        action = proposal.get("action")
        if action not in {"AI_PROPOSED_CANDIDATE", "EVIDENCE_INSUFFICIENT"}:
            raise ValueError("AI proposal receipt action is invalid.")
        smiles = proposal.get("proposed_smiles")
        source_hash = proposal.get("source_image_sha256")
        completeness = proposal.get("structure_completeness")
        if action == "AI_PROPOSED_CANDIDATE":
            if not isinstance(smiles, str) or not smiles.strip() or len(smiles) > 4096:
                raise ValueError("AI proposal receipt has invalid proposed_smiles.")
            if not isinstance(source_hash, str) or len(source_hash) != 64 or completeness != "CLOSED_STRUCTURE_CONFIRMED":
                raise ValueError("AI proposal receipt has invalid source binding.")
            if proposal.get("needs_second_review") is not True:
                raise ValueError("AI proposal receipt attempted to omit the independent review.")
        elif any(proposal.get(field) is not None for field in ("proposed_smiles", "source_image_sha256", "structure_completeness")):
            raise ValueError("Evidence-insufficient AI receipt contains a molecular graph.")
        confidence = proposal.get("confidence")
        return AiReviewDecision(
            action=str(action),
            confidence=float(confidence) if isinstance(confidence, (int, float)) and not isinstance(confidence, bool) and 0 <= float(confidence) <= 1 else None,
            visible_evidence=[str(item) for item in proposal.get("visible_evidence", []) if isinstance(item, str)],
            mismatch_locations=[str(item) for item in proposal.get("mismatch_locations", []) if isinstance(item, str)],
            needs_second_review=bool(proposal.get("needs_second_review", True)),
            needs_human_review=bool(proposal.get("needs_human_review", False)),
            notes=str(proposal["notes"])[:1000] if isinstance(proposal.get("notes"), str) else None,
            proposed_smiles=smiles.strip() if isinstance(smiles, str) else None,
            source_image_sha256=source_hash if isinstance(source_hash, str) else None,
            structure_completeness=completeness if isinstance(completeness, str) else None,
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
