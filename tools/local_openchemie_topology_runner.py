"""Figure-image-only OpenChemIE topology candidate runner.

RxnScribe supplies reactant/product/condition-region candidates.  MolCoref is
optional and can supply identifier boxes only when explicitly provisioned local
OCR assets are available.  This runner never loads MolScribe, DECIMER, RDKit,
or OpenChemIE's PDF parser, and it never emits SMILES.
"""

from __future__ import annotations

import argparse
import json
import sys
import types
from collections import defaultdict
from pathlib import Path
from typing import Any


def _patch_torchvision() -> None:
    import torchvision.models as tv_models

    original_resnet50 = tv_models.resnet50

    def local_resnet50(*args: Any, **kwargs: Any):
        # Checkpoints already contain the trained backbone.  Do not silently
        # fetch torchvision ImageNet weights at runner start.
        kwargs.pop("pretrained", None)
        kwargs["weights"] = None
        return original_resnet50(*args, **kwargs)

    tv_models.resnet50 = local_resnet50


def _patch_optional_dependencies() -> None:
    if "pycocotools" not in sys.modules:
        coco = types.ModuleType("pycocotools.coco")
        coco.COCO = object
        package = types.ModuleType("pycocotools")
        package.__path__ = []
        sys.modules["pycocotools"] = package
        sys.modules["pycocotools.coco"] = coco


def _prepare_rxnscribe(model_path: Path, device: str):
    _patch_torchvision()
    _patch_optional_dependencies()
    from rxnscribe.interface import RxnScribe

    # RxnScribe eagerly creates OCSR/OCR helpers even if predict_image receives
    # molscribe=False/ocr=False.  Disable both constructors before model init.
    RxnScribe.get_molscribe = lambda self: None
    RxnScribe.get_ocr_model = lambda self: None
    return RxnScribe(str(model_path), device=device)


def _prepare_coref(model_path: Path, device: str, ocr_model_dir: Path | None):
    _patch_torchvision()
    _patch_optional_dependencies()
    from rxnscribe.interface import MolDetect

    MolDetect.get_molscribe = lambda self: None
    if ocr_model_dir is None:
        MolDetect.get_ocr_model = lambda self: None
    else:
        import easyocr

        def local_ocr(self):
            return easyocr.Reader(
                ["en"],
                gpu=(str(self.device) != "cpu"),
                model_storage_directory=str(ocr_model_dir),
                download_enabled=False,
            )

        MolDetect.get_ocr_model = local_ocr
    return MolDetect(str(model_path), device=device, coref=True)


def _bbox(value: object) -> list[float] | None:
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return None
    try:
        x0, y0, x1, y1 = [float(item) for item in value]
    except (TypeError, ValueError):
        return None
    return [x0, y0, x1, y1] if x1 > x0 and y1 > y0 else None


def _key(bbox: list[float]) -> tuple[float, float, float, float]:
    return tuple(round(value, 5) for value in bbox)


def _direction(reactants: list[dict[str, object]], products: list[dict[str, object]]) -> str:
    def midpoint(rows: list[dict[str, object]]) -> tuple[float, float]:
        centers = [((row["bbox"][0] + row["bbox"][2]) / 2, (row["bbox"][1] + row["bbox"][3]) / 2) for row in rows]
        return sum(item[0] for item in centers) / len(centers), sum(item[1] for item in centers) / len(centers)

    if not reactants or not products:
        return "UNKNOWN"
    rx, ry = midpoint(reactants)
    px, py = midpoint(products)
    if abs(px - rx) >= abs(py - ry):
        return "LEFT_TO_RIGHT" if px > rx else "RIGHT_TO_LEFT"
    return "TOP_TO_BOTTOM" if py > ry else "BOTTOM_TO_TOP"


def _reaction_candidates(reactions: object) -> tuple[list[dict[str, object]], list[dict[str, object]], list[dict[str, object]]]:
    regions: dict[tuple[float, float, float, float], dict[str, object]] = {}
    conditions: dict[tuple[float, float, float, float], dict[str, object]] = {}
    candidates: list[dict[str, object]] = []
    if not isinstance(reactions, list):
        return [], [], []
    for index, reaction in enumerate(reactions, 1):
        if not isinstance(reaction, dict):
            continue
        sides: dict[str, list[dict[str, object]]] = {"reactants": [], "products": []}
        candidate_conditions: list[dict[str, object]] = []
        for role in ("reactants", "products"):
            for box in reaction.get(role, []):
                if not isinstance(box, dict) or int(box.get("category_id", -1)) != 1:
                    continue
                bbox = _bbox(box.get("bbox"))
                if bbox is None:
                    continue
                row = {"bbox": bbox, "coordinate_system": "NORMALIZED_TOP_LEFT", "source": "OpenChemIE-RxnScribe", "raw_score": box.get("score")}
                regions.setdefault(_key(bbox), row)
                sides[role].append(row)
        for box in reaction.get("conditions", []):
            if not isinstance(box, dict):
                continue
            bbox = _bbox(box.get("bbox"))
            if bbox is None:
                continue
            row = {"bbox": bbox, "coordinate_system": "NORMALIZED_TOP_LEFT", "source": "OpenChemIE-RxnScribe", "text": box.get("text")}
            conditions.setdefault(_key(bbox), row)
            candidate_conditions.append(row)
        if sides["reactants"] and sides["products"]:
            candidates.append(
                {
                    "candidate_id": f"rxnscribe-reaction-{index:03d}",
                    "reactants": sides["reactants"],
                    "products": sides["products"],
                    "conditions": candidate_conditions,
                    "direction": _direction(sides["reactants"], sides["products"]),
                    # RxnScribe reports roles but no physical arrow bbox.
                    "arrow_bbox": None,
                    "source": "OpenChemIE-RxnScribe",
                }
            )
    return list(regions.values()), list(conditions.values()), candidates


def _text(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    if isinstance(value, list):
        values = [str(item).strip() for item in value if str(item).strip()]
        return " ".join(values) if values else None
    return None


def _coref_observations(model: object, image: object, enable_ocr: bool) -> tuple[list[dict[str, object]], dict[str, object]]:
    predictions = model.predict_image(image, coref=True, ocr=enable_ocr)
    if not isinstance(predictions, dict):
        return [], {"status": "INVALID_OUTPUT"}
    bboxes = predictions.get("bboxes", [])
    pairs = predictions.get("corefs", [])
    observations: list[dict[str, object]] = []
    if isinstance(bboxes, list):
        for index, row in enumerate(bboxes):
            if not isinstance(row, dict) or int(row.get("category_id", -1)) != 3:
                continue
            bbox = _bbox(row.get("bbox"))
            text = _text(row.get("text"))
            if bbox is not None and text is not None:
                observations.append({"bbox": bbox, "coordinate_system": "NORMALIZED_TOP_LEFT", "text": text, "source": "MOLCOREF"})
    return observations, {"status": "AVAILABLE", "coref_pair_count": len(pairs) if isinstance(pairs, list) else 0, "identifier_text_count": len(observations)}


def _payload(status: str, *, message: str | None = None, runtime: dict[str, object] | None = None, regions: list[dict[str, object]] | None = None, arrows: list[dict[str, object]] | None = None, conditions: list[dict[str, object]] | None = None, labels: list[dict[str, object]] | None = None, reactions: list[dict[str, object]] | None = None) -> dict[str, object]:
    result: dict[str, object] = {
        "status": status,
        "structure_regions": regions or [],
        "arrows": arrows or [],
        "condition_regions": conditions or [],
        "label_observations": labels or [],
        "reaction_candidates": reactions or [],
        "runtime": runtime or {},
    }
    if message:
        result["message"] = message
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--rxnscribe-model", type=Path, required=True)
    parser.add_argument("--coref-model", type=Path, default=None)
    parser.add_argument("--enable-coref", action="store_true")
    parser.add_argument("--enable-local-ocr", action="store_true")
    parser.add_argument("--easyocr-model-dir", type=Path, default=None)
    parser.add_argument("--device", default="cpu")
    args = parser.parse_args()
    try:
        request = json.load(sys.stdin)
        image_path = Path(str(request["image_path"])).resolve(strict=True)
        if not args.rxnscribe_model.is_file():
            print(json.dumps(_payload("RXNSCRIBE_CHECKPOINT_MISSING", message="RxnScribe checkpoint does not exist."), ensure_ascii=False))
            return 0
        from PIL import Image

        with Image.open(image_path) as source:
            image = source.convert("RGB")
        rxnscribe = _prepare_rxnscribe(args.rxnscribe_model.resolve(), args.device)
        raw_reactions = rxnscribe.predict_image(image, molscribe=False, ocr=False)
        regions, conditions, reaction_candidates = _reaction_candidates(raw_reactions)
        labels: list[dict[str, object]] = []
        coref_runtime: dict[str, object] = {"status": "NOT_REQUESTED"}
        if args.enable_coref:
            if args.coref_model is None or not args.coref_model.is_file():
                coref_runtime = {"status": "COREF_CHECKPOINT_MISSING"}
            elif args.enable_local_ocr and (args.easyocr_model_dir is None or not args.easyocr_model_dir.is_dir()):
                coref_runtime = {"status": "LOCAL_OCR_ASSETS_MISSING"}
            else:
                coref = _prepare_coref(args.coref_model.resolve(), args.device, args.easyocr_model_dir if args.enable_local_ocr else None)
                labels, coref_runtime = _coref_observations(coref, image, args.enable_local_ocr)
        print(
            json.dumps(
                _payload(
                    "CANDIDATES_PARTIAL" if not labels else "CANDIDATES_AVAILABLE",
                    runtime={
                        "engine": "OpenChemIE-RxnScribe",
                        "device": args.device,
                        "reaction_candidates": "AVAILABLE",
                        "physical_arrow_bboxes": "NOT_EXPOSED_BY_RXNSCRIBE",
                        "molscribe_called": False,
                        "rxnscribe_ocr_called": False,
                        "coref": coref_runtime,
                    },
                    regions=regions,
                    conditions=conditions,
                    labels=labels,
                    reactions=reaction_candidates,
                ),
                ensure_ascii=False,
            )
        )
    except Exception as exc:
        print(json.dumps(_payload("MODEL_INFERENCE_FAILED", message=f"{type(exc).__name__}: {exc}"[:500]), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
