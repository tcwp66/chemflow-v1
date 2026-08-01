"""One-shot or persistent Figure-image-only topology candidate runner.

RxnScribe supplies reactant/product/condition-region candidates.  MolCoref is
optional and can supply identifier boxes only when explicitly provisioned local
OCR assets are available.  This runner never loads MolScribe, DECIMER, RDKit,
or OpenChemIE's PDF parser, and it never emits SMILES.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import sys
import time
import types
from collections import defaultdict
from pathlib import Path
from typing import Any


_PROTOCOL_VERSION = "chemflow-persistent-jsonl-1.0"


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


def _prepare_moldetect(model_path: Path, device: str):
    """Load the local bbox-only MolDetect checkpoint without OCSR or OCR.

    MolDetect provides *geometry only* here.  It cannot add reaction roles,
    labels, conditions, or structures; those remain governed by RxnScribe and
    the downstream bounded label resolver.  Explicitly disabling the optional
    helpers also prevents an accidental model download or an OCSR invocation.
    """

    _patch_torchvision()
    _patch_optional_dependencies()
    from rxnscribe.interface import MolDetect

    MolDetect.get_molscribe = lambda self: None
    MolDetect.get_ocr_model = lambda self: None
    return MolDetect(str(model_path), device=device, coref=False)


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


def _moldetect_regions(model: object, image: object) -> tuple[list[dict[str, object]], dict[str, object]]:
    """Expose category-1 MolDetect boxes as candidate structure regions only."""

    predictions = model.predict_image(image, molscribe=False, coref=False, ocr=False)
    if not isinstance(predictions, list):
        return [], {"status": "INVALID_OUTPUT"}
    regions: list[dict[str, object]] = []
    for row in predictions:
        if not isinstance(row, dict) or int(row.get("category_id", -1)) != 1:
            continue
        bbox = _bbox(row.get("bbox"))
        if bbox is not None:
            regions.append(
                {
                    "bbox": bbox,
                    "coordinate_system": "NORMALIZED_TOP_LEFT",
                    "source": "OpenChemIE-MolDetect",
                    "raw_score": row.get("score"),
                }
            )
    return regions, {"status": "AVAILABLE", "molecular_region_count": len(regions)}


def _iou(left: list[float], right: list[float]) -> float:
    x0, y0 = max(left[0], right[0]), max(left[1], right[1])
    x1, y1 = min(left[2], right[2]), min(left[3], right[3])
    intersection = max(0.0, x1 - x0) * max(0.0, y1 - y0)
    union = (left[2] - left[0]) * (left[3] - left[1]) + (right[2] - right[0]) * (right[3] - right[1]) - intersection
    return intersection / union if union else 0.0


def _supplement_regions(
    rxnscribe_regions: list[dict[str, object]], moldetect_regions: list[dict[str, object]]
) -> tuple[list[dict[str, object]], int]:
    """Keep RxnScribe's template boxes and add only distinct detector boxes.

    Deduplication avoids creating two coincident top-template objects, which
    would make a later label binding ambiguous.  It never merges neighbouring
    lower-scope structures: only a substantial same-object overlap is removed.
    """

    retained = list(rxnscribe_regions)
    kept_boxes = [row.get("bbox") for row in retained if isinstance(row.get("bbox"), list)]
    suppressed = 0
    for row in sorted(moldetect_regions, key=lambda item: (float(item["bbox"][1]), float(item["bbox"][0]))):
        bbox = row.get("bbox")
        if not isinstance(bbox, list) or any(_iou(bbox, existing) >= 0.45 for existing in kept_boxes if isinstance(existing, list)):
            suppressed += 1
            continue
        retained.append(row)
        kept_boxes.append(bbox)
    return retained, suppressed


def _emit(payload: dict[str, object]) -> None:
    # This boundary must remain UTF-8 even when a path contains non-ASCII text.
    sys.stdout.buffer.write(json.dumps(payload, ensure_ascii=False).encode("utf-8"))


def _emit_line(payload: dict[str, object]) -> None:
    sys.stdout.buffer.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n")
    sys.stdout.buffer.flush()


def _sha256_value(value: object) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _path_digest(path: Path) -> str:
    if path.is_file():
        return _file_digest(path)
    rows = [
        {"path": item.relative_to(path).as_posix(), "sha256": _file_digest(item)}
        for item in sorted((candidate for candidate in path.rglob("*") if candidate.is_file()), key=lambda item: item.as_posix())
    ]
    if not rows:
        raise FileNotFoundError(f"Model directory contains no files: {path}")
    return _sha256_value(rows)


class _PersistentTopologyEngine:
    """Load all explicitly selected image models once for a JSONL stage."""

    def __init__(self, args: argparse.Namespace) -> None:
        model_paths = [args.rxnscribe_model.resolve()]
        if not model_paths[0].is_file():
            raise FileNotFoundError(f"RxnScribe checkpoint does not exist: {model_paths[0]}")
        if args.enable_coref:
            if args.coref_model is None or not args.coref_model.is_file():
                raise FileNotFoundError("MolCoref checkpoint is required when --enable-coref is used.")
            model_paths.append(args.coref_model.resolve())
            if args.enable_local_ocr:
                if args.easyocr_model_dir is None or not args.easyocr_model_dir.is_dir():
                    raise FileNotFoundError("Local OCR assets are required when --enable-local-ocr is used.")
                model_paths.append(args.easyocr_model_dir.resolve())
        if args.enable_moldetect:
            if args.moldetect_model is None or not args.moldetect_model.is_file():
                raise FileNotFoundError("MolDetect checkpoint is required when --enable-moldetect is used.")
            model_paths.append(args.moldetect_model.resolve())
        self.model_path_sha256 = {str(path): _path_digest(path) for path in model_paths}
        self.model_fingerprint = _sha256_value(sorted(self.model_path_sha256.values()))
        self.device = args.device
        started = time.perf_counter()
        with contextlib.redirect_stdout(sys.stderr):
            self.rxnscribe = _prepare_rxnscribe(args.rxnscribe_model.resolve(), args.device)
            self.moldetect = _prepare_moldetect(args.moldetect_model.resolve(), args.device) if args.enable_moldetect else None
            self.coref = _prepare_coref(
                args.coref_model.resolve(),
                args.device,
                args.easyocr_model_dir.resolve() if args.enable_local_ocr else None,
            ) if args.enable_coref else None
        self.model_load_seconds = time.perf_counter() - started
        self.enable_local_ocr = bool(args.enable_local_ocr)

    def extract(self, request: dict[str, object]) -> dict[str, object]:
        request_id = request.get("request_id")
        image_path = Path(str(request["image_path"])).resolve(strict=True)
        actual_hash = _file_digest(image_path)
        expected_hash = request.get("image_sha256")
        if isinstance(expected_hash, str) and expected_hash and expected_hash != actual_hash:
            return _payload(
                "INPUT_HASH_MISMATCH",
                message="Figure image SHA-256 does not match the request.",
                runtime={"image_sha256": actual_hash},
            ) | {"request_id": request_id, "image_sha256": expected_hash}
        from PIL import Image

        with Image.open(image_path) as source:
            image = source.convert("RGB")
        started = time.perf_counter()
        with contextlib.redirect_stdout(sys.stderr):
            raw_reactions = self.rxnscribe.predict_image(image, molscribe=False, ocr=False)
            regions, conditions, reaction_candidates = _reaction_candidates(raw_reactions)
            moldetect_runtime: dict[str, object] = {"status": "NOT_REQUESTED"}
            if self.moldetect is not None:
                detected_regions, moldetect_runtime = _moldetect_regions(self.moldetect, image)
                regions, suppressed = _supplement_regions(regions, detected_regions)
                moldetect_runtime = {
                    **moldetect_runtime,
                    "suppressed_overlap_count": suppressed,
                    "supplemented_region_count": len(detected_regions) - suppressed,
                }
            labels: list[dict[str, object]] = []
            coref_runtime: dict[str, object] = {"status": "NOT_REQUESTED"}
            if self.coref is not None:
                labels, coref_runtime = _coref_observations(self.coref, image, self.enable_local_ocr)
        inference_seconds = time.perf_counter() - started
        return _payload(
            "CANDIDATES_PARTIAL" if not labels else "CANDIDATES_AVAILABLE",
            runtime={
                "engine": "OpenChemIE-RxnScribe",
                "device": self.device,
                "reaction_candidates": "AVAILABLE",
                "physical_arrow_bboxes": "NOT_EXPOSED_BY_RXNSCRIBE",
                "molscribe_called": False,
                "rxnscribe_ocr_called": False,
                "coref": coref_runtime,
                "moldetect": moldetect_runtime,
                "model_load_count": 1,
                "model_load_seconds": round(self.model_load_seconds, 6),
                "inference_seconds": round(inference_seconds, 6),
                "image_sha256": actual_hash,
                "network_access": False,
            },
            regions=regions,
            conditions=conditions,
            labels=labels,
            reactions=reaction_candidates,
        ) | {"request_id": request_id, "image_sha256": actual_hash}


def _serve(args: argparse.Namespace) -> int:
    try:
        engine = _PersistentTopologyEngine(args)
    except Exception as exc:
        _emit_line({"status": "STARTUP_FAILED", "error_code": "MODEL_LOAD_FAILED", "error_message": f"{type(exc).__name__}: {exc}"[:500]})
        return 1
    _emit_line(
        {
            "status": "READY",
            "protocol_version": _PROTOCOL_VERSION,
            "model_fingerprint": engine.model_fingerprint,
            "runtime": {
                "engine": "OpenChemIE-RxnScribe",
                "device": engine.device,
                "model_path_sha256": engine.model_path_sha256,
                "model_load_count": 1,
                "model_load_seconds": round(engine.model_load_seconds, 6),
                "network_access": False,
            },
        }
    )
    for line in sys.stdin:
        request_id: object = None
        request_image_sha256: object = None
        try:
            request = json.loads(line)
            if not isinstance(request, dict):
                raise ValueError("request must be a JSON object")
            request_id = request.get("request_id")
            request_image_sha256 = request.get("image_sha256")
            result = engine.extract(request)
        except Exception as exc:
            result = _payload("MODEL_INFERENCE_FAILED", message=f"{type(exc).__name__}: {exc}"[:500])
            result["request_id"] = request_id
            result["image_sha256"] = request_image_sha256
        _emit_line(result)
    return 0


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
    parser.add_argument("--moldetect-model", type=Path, default=None)
    parser.add_argument("--enable-moldetect", action="store_true")
    parser.add_argument("--enable-local-ocr", action="store_true")
    parser.add_argument("--easyocr-model-dir", type=Path, default=None)
    parser.add_argument("--device", default="cpu")
    parser.add_argument("--serve", action="store_true", help="Load selected models once and serve UTF-8 JSONL requests until stdin closes")
    args = parser.parse_args()
    if args.serve:
        return _serve(args)
    request_id: object = None
    request_image_sha256: object = None
    actual_hash: str | None = None
    try:
        request = json.load(sys.stdin)
        if not isinstance(request, dict):
            raise ValueError("request must be a JSON object")
        request_id = request.get("request_id")
        request_image_sha256 = request.get("image_sha256")
        image_path = Path(str(request["image_path"])).resolve(strict=True)
        actual_hash = _file_digest(image_path)
        expected_hash = request.get("image_sha256")
        if isinstance(expected_hash, str) and expected_hash and expected_hash != actual_hash:
            _emit(
                _payload(
                    "INPUT_HASH_MISMATCH",
                    message="Figure image SHA-256 does not match the request.",
                    runtime={"image_sha256": actual_hash},
                ) | {"request_id": request_id, "image_sha256": request_image_sha256}
            )
            return 0
        if not args.rxnscribe_model.is_file():
            _emit(
                _payload("RXNSCRIBE_CHECKPOINT_MISSING", message="RxnScribe checkpoint does not exist.")
                | {"request_id": request_id, "image_sha256": actual_hash}
            )
            return 0
        from PIL import Image

        with Image.open(image_path) as source:
            image = source.convert("RGB")
        rxnscribe = _prepare_rxnscribe(args.rxnscribe_model.resolve(), args.device)
        raw_reactions = rxnscribe.predict_image(image, molscribe=False, ocr=False)
        regions, conditions, reaction_candidates = _reaction_candidates(raw_reactions)
        moldetect_runtime: dict[str, object] = {"status": "NOT_REQUESTED"}
        if args.enable_moldetect:
            if args.moldetect_model is None or not args.moldetect_model.is_file():
                moldetect_runtime = {"status": "MOLDETECT_CHECKPOINT_MISSING"}
            else:
                detector = _prepare_moldetect(args.moldetect_model.resolve(), args.device)
                detected_regions, moldetect_runtime = _moldetect_regions(detector, image)
                regions, suppressed = _supplement_regions(regions, detected_regions)
                moldetect_runtime = {**moldetect_runtime, "suppressed_overlap_count": suppressed, "supplemented_region_count": len(detected_regions) - suppressed}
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
        _emit(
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
                    "moldetect": moldetect_runtime,
                },
                regions=regions,
                conditions=conditions,
                labels=labels,
                reactions=reaction_candidates,
            ) | {"request_id": request_id, "image_sha256": actual_hash}
        )
    except Exception as exc:
        failure = _payload("MODEL_INFERENCE_FAILED", message=f"{type(exc).__name__}: {exc}"[:500])
        failure["request_id"] = request_id
        failure["image_sha256"] = request_image_sha256
        _emit(failure)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
