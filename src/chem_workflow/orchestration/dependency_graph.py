from __future__ import annotations

STAGE_ORDER = (
    "document_parser",
    "semantic_parser",
    "paper_evidence_index",
    "topology_parser",
    "multimodal_mapper",
    "reaction_scene",
    "ai_scene_planner",
    "structure_segmenter",
    "crop_qc",
    "ocsr",
    "candidate_evidence",
    "evidence_arbitration",
    "structure_resolver",
    "validator",
    "visual_structure_reviewer",
    "structure_identity",
    "stereo_evidence",
    "structure_state_machine",
    "reaction_graph",
    "exporter",
)

DEPENDENCIES: dict[str, tuple[str, ...]] = {
    "document_parser": (),
    "semantic_parser": ("document_parser",),
    # Paper-level semantic indexing is a read-only, non-releasing branch.  It
    # must complete once per document before local candidate retrieval.
    "paper_evidence_index": ("document_parser", "semantic_parser"),
    # Text/caption/table semantics is the global reaction contract.  Visual
    # topology receives that contract only to target public page regions; it
    # cannot alter a semantic role or create a release decision.
    "topology_parser": ("document_parser", "semantic_parser"),
    "multimodal_mapper": ("semantic_parser", "topology_parser"),
    # The scene builder makes the global text/caption interpretation an
    # explicit, hash-bound visual-routing artifact.  It does not recognise
    # molecules or release a record.
    "reaction_scene": ("semantic_parser", "paper_evidence_index", "topology_parser", "multimodal_mapper"),
    # The visual model is constrained to hash-bound Figure geometry.  It may
    # nominate template and instance regions, but never chemical identities,
    # roles, or release flags.
    "ai_scene_planner": ("reaction_scene", "topology_parser"),
    # Structure crops are restricted to candidates that the semantic-to-visual
    # mapping selected.  Unanchored topology remains diagnostic/audit evidence
    # and does not start OCSR work.
    "structure_segmenter": ("document_parser", "topology_parser", "multimodal_mapper", "reaction_scene", "ai_scene_planner"),
    "crop_qc": ("structure_segmenter", "reaction_scene"),
    "ocsr": ("crop_qc",),
    "candidate_evidence": ("paper_evidence_index", "crop_qc", "ocsr"),
    # Tiered candidate sidecars never release a structure or reaction.  The
    # pre-existing resolver/validator/graph chain remains the only formal path.
    "evidence_arbitration": ("candidate_evidence",),
    "structure_resolver": ("ocsr",),
    "validator": ("structure_resolver",),
    "visual_structure_reviewer": ("validator", "structure_resolver", "crop_qc"),
    "structure_identity": ("crop_qc", "ocsr", "structure_resolver", "validator", "visual_structure_reviewer"),
    "stereo_evidence": ("semantic_parser", "topology_parser", "multimodal_mapper", "structure_resolver", "validator", "visual_structure_reviewer"),
    "structure_state_machine": ("crop_qc", "ocsr", "candidate_evidence", "structure_resolver", "validator", "visual_structure_reviewer", "structure_identity", "stereo_evidence"),
    # Graph release remains strict and requires both independently completed
    # branches.  A confirmed pool is necessary but never sufficient.
    "reaction_graph": ("multimodal_mapper", "structure_resolver", "validator", "visual_structure_reviewer", "structure_identity", "stereo_evidence"),
    "exporter": ("reaction_graph",),
}


def validate_dependency_graph() -> None:
    seen: set[str] = set()
    for stage_id in STAGE_ORDER:
        missing = set(DEPENDENCIES[stage_id]) - seen
        if missing:
            raise ValueError(f"Dependencies must precede {stage_id}: {sorted(missing)}")
        seen.add(stage_id)
