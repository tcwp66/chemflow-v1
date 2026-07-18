from __future__ import annotations

STAGE_ORDER = (
    "document_parser",
    "semantic_parser",
    "topology_parser",
    "multimodal_mapper",
    "structure_segmenter",
    "crop_qc",
    "ocsr",
    "structure_resolver",
    "validator",
    "visual_structure_reviewer",
    "reaction_graph",
    "exporter",
)

DEPENDENCIES: dict[str, tuple[str, ...]] = {
    "document_parser": (),
    "semantic_parser": ("document_parser",),
    "topology_parser": ("document_parser",),
    "multimodal_mapper": ("semantic_parser", "topology_parser"),
    "structure_segmenter": ("document_parser", "topology_parser", "multimodal_mapper"),
    "crop_qc": ("structure_segmenter",),
    "ocsr": ("crop_qc",),
    "structure_resolver": ("ocsr", "semantic_parser"),
    "validator": ("structure_resolver", "multimodal_mapper"),
    "visual_structure_reviewer": ("validator", "structure_resolver", "crop_qc"),
    "reaction_graph": ("multimodal_mapper", "structure_resolver", "validator", "visual_structure_reviewer"),
    "exporter": ("reaction_graph",),
}


def validate_dependency_graph() -> None:
    seen: set[str] = set()
    for stage_id in STAGE_ORDER:
        missing = set(DEPENDENCIES[stage_id]) - seen
        if missing:
            raise ValueError(f"Dependencies must precede {stage_id}: {sorted(missing)}")
        seen.add(stage_id)
