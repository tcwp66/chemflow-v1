from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np

from chem_workflow.modules.visual_reviewer.programmatic import audit_depiction, audit_model_source_graph


def _write(path: Path, image: np.ndarray) -> None:
    ok, encoded = cv2.imencode(".png", image)
    assert ok
    path.write_bytes(encoded.tobytes())


def _molecule(*, substituent: bool = False, block: bool = False) -> np.ndarray:
    image = np.full((240, 320, 3), 255, dtype=np.uint8)
    hexagon = np.array([(110, 60), (165, 90), (165, 150), (110, 180), (55, 150), (55, 90)], dtype=np.int32)
    cv2.polylines(image, [hexagon], True, (0, 0, 0), 3)
    cv2.line(image, (165, 90), (220, 58), (0, 0, 0), 3)
    if substituent:
        cv2.line(image, (110, 180), (165, 208), (0, 0, 0), 3)
    if block:
        cv2.rectangle(image, (225, 130), (315, 230), (120, 120, 120), thickness=-1)
    return image


def test_exact_depiction_passes(tmp_path: Path) -> None:
    path = tmp_path / "source.png"
    _write(path, _molecule())
    result = audit_depiction(source_crop=path, rdkit_render=path)
    assert result["status"] == "PROGRAMMATIC_VISUAL_PASS"


def test_one_substituent_difference_requires_review(tmp_path: Path) -> None:
    source, render = tmp_path / "source.png", tmp_path / "render.png"
    _write(source, _molecule(substituent=True))
    _write(render, _molecule())
    result = audit_depiction(source_crop=source, rdkit_render=render)
    assert result["status"] == "PROGRAMMATIC_VISUAL_REVIEW_REQUIRED"
    local = next(item for item in result["checks"] if item["id"] == "largest_local_difference")
    assert local["passed"] is False


def test_large_panel_contamination_requires_review(tmp_path: Path) -> None:
    source, render = tmp_path / "source.png", tmp_path / "render.png"
    _write(source, _molecule(block=True))
    _write(render, _molecule())
    result = audit_depiction(source_crop=source, rdkit_render=render)
    assert result["status"] == "PROGRAMMATIC_VISUAL_REVIEW_REQUIRED"
    contamination = next(item for item in result["checks"] if item["id"] == "source_contamination")
    assert contamination["passed"] is False


def test_source_graph_audit_expands_registry_abbreviations_without_mutating_smiles(tmp_path: Path) -> None:
    registry = tmp_path / "registry.json"
    registry.write_text('{"registry_version":"test","fixed_abbreviations":[{"canonical_abbr":"tBu","display_variants":"tBu; t-Bu","attachment_smiles":"[*:1]C(C)(C)C","rdkit_valid":true}]}', encoding="utf-8")
    config = tmp_path / "config.json"
    config.write_text('{"registry_path":"registry.json"}', encoding="utf-8")
    candidate = {"model_confidence": 0.9, "worker_runtime": {"source_graph": {"atoms": [{"atom_symbol":"C","x":1,"y":1}, {"atom_symbol":"t-Bu","x":2,"y":2}], "bonds": [{"bond_type":"single"}]}}}
    result = audit_model_source_graph(candidate=candidate, rdkit_audit={"atom_count": 5, "bond_count": 4, "elements": {"C": 5}, "stereo": {}}, abbreviation_registry_config_path=config)
    assert result["status"] == "PROGRAMMATIC_SOURCE_GRAPH_PASS"
    assert result["controlled_abbreviations"] == ["tBu"]
    assert result["unresolved_abbreviation_tokens"] == []


def test_source_graph_audit_retains_crop_bound_wedge_observation(tmp_path: Path) -> None:
    crop = tmp_path / "crop.png"
    _write(crop, np.full((100, 120, 3), 255, dtype=np.uint8))
    candidate = {
        "model_confidence": 0.9,
        "input_image_path": str(crop),
        "worker_runtime": {
            "source_graph": {
                "atoms": [
                    {"atom_symbol": "[C@H]", "confidence": 0.91, "x": 0.25, "y": 0.25},
                    {"atom_symbol": "O", "confidence": 0.95, "x": 0.5, "y": 0.5},
                ],
                "bonds": [{"bond_type": "solid wedge", "confidence": 0.96, "endpoint_atoms": [0, 1]}],
            }
        },
    }
    result = audit_model_source_graph(
        candidate=candidate,
        rdkit_audit={"atom_count": 2, "bond_count": 1, "elements": {"C": 1, "O": 1}, "stereo": {"has_stereo_marking": True}},
        abbreviation_registry_config_path=None,
    )
    assert result["status"] == "PROGRAMMATIC_SOURCE_GRAPH_PASS"
    assert result["stereo_model_pass"] is True
    assert result["source_stereo_observations"] == [
        {
            "source_region": result["source_stereo_observations"][0]["source_region"],
            "source_mark": "SOLID_WEDGE",
            "source_atom_indices": [0, 1],
            "source_atom_symbols": ["[C@H]", "O"],
            "bond_index": 0,
            "confidence": 0.91,
        }
    ]
