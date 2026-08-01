"""Block-native OpenChemIE candidate runner.

This small command-line boundary is deliberately separate from the workflow
package because the local OpenChemIE installation uses its own Python runtime.
It accepts one public document-layout text block on stdin and emits candidate
entities/relations on stdout.  It never receives a PDF and never emits a final
reaction event, role, SMILES, or condition value.

Example (command must be supplied after --openchemie-command):
    C:\\...\\e\\oc\\python.exe tools\\local_openchemie_text_runner.py
        --chemrxn-model-dir C:\\...\\models\\OpenChemIE\\ChemRxnExtractor\\cre_models_v0.1
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any


def _sentences(text: str) -> list[str]:
    return [sentence.strip() for sentence in re.split(r"(?<=[.!?])\s+", text) if sentence.strip()]


def _load_chemner(model_path: Path, tokenizer_dir: Path, device: str) -> Any:
    """Run ChemNER from its Lightning checkpoint without re-downloading BioBERT.

    ``best.ckpt`` already contains all 391 encoder/classifier parameters.  The
    official BioBERT directory is used solely for its exact config and tokenizer
    assets, so inference stays fully offline and does not duplicate the backbone
    weight file.
    """

    import torch
    from chemiener import ChemNER
    from chemiener.dataset import NERDataset, get_collate_fn
    from chemiener.utils import get_class_to_index
    from transformers import AutoConfig, AutoModelForTokenClassification

    class_to_index = get_class_to_index("chemdner")
    config = AutoConfig.from_pretrained(str(tokenizer_dir), local_files_only=True)
    config.num_labels = len(class_to_index)
    config.id2label = {index: label for label, index in class_to_index.items()}
    config.label2id = dict(class_to_index)
    states = torch.load(model_path, map_location="cpu")["state_dict"]
    state_dict = {key.removeprefix("model."): value for key, value in states.items()}
    token_model = AutoModelForTokenClassification.from_config(config)
    incompatible = token_model.load_state_dict(state_dict, strict=False)
    if incompatible.missing_keys or incompatible.unexpected_keys:
        raise RuntimeError(
            "ChemNER checkpoint does not match the official tokenizer/config assets: "
            f"missing={incompatible.missing_keys[:5]}, unexpected={incompatible.unexpected_keys[:5]}"
        )
    model = ChemNER.__new__(ChemNER)
    model.args = SimpleNamespace(roberta_checkpoint=str(tokenizer_dir), corpus="chemdner", cache_dir=None)
    model.device = torch.device(device)
    model.model = token_model.to(model.device)
    model.model.eval()
    model.collate = get_collate_fn()
    model.dataset = NERDataset(model.args, data_file=None)
    model.class_to_index = class_to_index
    model.index_to_class = {index: label for label, index in class_to_index.items()}
    return model


def _chemner_candidates(model: Any, text: str) -> list[dict[str, object]]:
    from chemiener import ChemNER

    result = ChemNER.predict_strings(model, [text], batch_size=1)[0]
    candidates: list[dict[str, object]] = []
    for entity_type, span in result:
        start, end = int(span[0]), int(span[1])
        candidates.append(
            {
                "source": "ChemNER",
                "entity_type": str(entity_type),
                "text": text[start:end],
                "char_span": [start, end],
            }
        )
    return candidates


def _restore_legacy_role_pooler(extractor: Any, model_dir: Path) -> bool:
    """Restore the CLS pooler required by the legacy role-labeling checkpoint.

    ChemRxnExtractor's ``BertCRFForRoleLabeling`` subclasses modern
    ``BertForTokenClassification``.  The latter constructs ``BertModel`` with
    ``add_pooling_layer=False``, although the legacy forward method still reads
    ``outputs[1]``.  The checkpoint contains the otherwise discarded
    ``bert.pooler.*`` weights, so restore them in-memory rather than editing the
    installed package, environment, or model directory.
    """

    role_model = extractor.role_extractor
    if getattr(role_model.bert, "pooler", None) is not None:
        return False
    import torch
    from transformers.models.bert.modeling_bert import BertPooler

    checkpoint_path = model_dir / "role" / "pytorch_model.bin"
    if not checkpoint_path.is_file():
        raise FileNotFoundError(f"Role checkpoint is missing: {checkpoint_path}")
    checkpoint = torch.load(checkpoint_path, map_location="cpu")
    pooler_state = {
        key.removeprefix("bert.pooler."): value
        for key, value in checkpoint.items()
        if key.startswith("bert.pooler.")
    }
    if not pooler_state:
        raise RuntimeError("Role checkpoint has no bert.pooler weights for the required compatibility patch.")
    pooler = BertPooler(role_model.config)
    pooler.load_state_dict(pooler_state, strict=True)
    role_model.bert.pooler = pooler.to(extractor.device)
    role_model.bert.pooler.eval()
    return True


def _load_chemrxn(model_dir: Path, device: str) -> tuple[Any, bool]:
    from chemrxnextractor import RxnExtractor
    extractor = RxnExtractor(str(model_dir), use_cuda=device.startswith("cuda"))
    pooler_restored = _restore_legacy_role_pooler(extractor, model_dir)
    return extractor, pooler_restored


def _chemrxn_candidates(extractor: Any, text: str) -> list[dict[str, object]]:
    sentences = _sentences(text)
    if not sentences:
        return []
    raw = extractor.get_reactions(sentences)
    return [
        {"source": "ChemRxnExtractor", "sentence": sentence, "sentence_index": index, "raw_relation": relation}
        for index, (sentence, relation) in enumerate(zip(sentences, raw))
        if relation
    ]


class OpenChemIETextEngine:
    """Load OpenChemIE once and serve bounded block-local candidate requests."""

    def __init__(self, *, chemrxn_model_dir: Path, chemner_model: Path | None, chemner_tokenizer_dir: Path | None, device: str) -> None:
        if not chemrxn_model_dir.is_dir():
            raise FileNotFoundError(f"ChemRxnExtractor model directory is unavailable: {chemrxn_model_dir}")
        self.device = device
        self.chemrxn_model_dir = chemrxn_model_dir
        self.chemner_model = chemner_model
        self.chemner_tokenizer_dir = chemner_tokenizer_dir
        self.runtime: dict[str, object] = {"device": device, "chemrxn_model_dir": str(chemrxn_model_dir), "chemner_enabled": chemner_model is not None}
        if chemner_model is not None:
            if not chemner_model.is_file():
                raise FileNotFoundError(f"ChemNER checkpoint is unavailable: {chemner_model}")
            if chemner_tokenizer_dir is None:
                raise ValueError("ChemNER tokenizer directory is required when ChemNER is enabled.")
            missing = [str(chemner_tokenizer_dir / filename) for filename in ("config.json", "vocab.txt") if not (chemner_tokenizer_dir / filename).is_file()]
            if missing:
                raise FileNotFoundError(f"ChemNER tokenizer assets are unavailable: {missing}")
            os.environ["HF_HUB_OFFLINE"] = "1"
            os.environ["TRANSFORMERS_OFFLINE"] = "1"
            started = time.perf_counter()
            self.chemner = _load_chemner(chemner_model, chemner_tokenizer_dir, device)
            self.runtime["chemner_model_load_seconds"] = round(time.perf_counter() - started, 6)
        else:
            self.chemner = None
        started = time.perf_counter()
        self.chemrxn, pooler_restored = _load_chemrxn(chemrxn_model_dir, device)
        self.runtime["chemrxn_model_load_seconds"] = round(time.perf_counter() - started, 6)
        self.runtime["legacy_role_pooler_restored"] = pooler_restored

    @classmethod
    def from_values(cls, *, chemrxn_model_dir: str, chemner_model: str | None, chemner_tokenizer_dir: str | None, device: str) -> "OpenChemIETextEngine":
        return cls(
            chemrxn_model_dir=Path(chemrxn_model_dir),
            chemner_model=Path(chemner_model) if chemner_model else None,
            chemner_tokenizer_dir=Path(chemner_tokenizer_dir) if chemner_tokenizer_dir else None,
            device=device,
        )

    def extract(self, request: dict[str, object]) -> dict[str, object]:
        started = time.perf_counter()
        block_id = request.get("block_id")
        text = request.get("text")
        if not isinstance(block_id, str) or not isinstance(text, str) or not text.strip():
            raise ValueError("request requires non-empty string block_id and text.")
        input_ready = time.perf_counter()
        entities = _chemner_candidates(self.chemner, text) if self.chemner is not None else []
        relations = _chemrxn_candidates(self.chemrxn, text)
        inference_done = time.perf_counter()
        return {
            "status": "CANDIDATES_AVAILABLE",
            "entities": entities,
            "relations": relations,
            "runtime": {
                "block_id": block_id,
                **self.runtime,
                "input_prepare_seconds": round(input_ready - started, 6),
                "inference_seconds": round(inference_done - input_ready, 6),
                "postprocess_seconds": round(time.perf_counter() - inference_done, 6),
            },
        }


def main() -> int:
    parser = argparse.ArgumentParser(description="OpenChemIE candidate-only text-block runner")
    parser.add_argument("--chemrxn-model-dir", type=Path, required=True)
    parser.add_argument("--chemner-model", type=Path, default=None)
    parser.add_argument("--chemner-tokenizer-dir", type=Path, default=None)
    parser.add_argument("--chemner-backbone-repo", default="dmis-lab/biobert-large-cased-v1.1")
    parser.add_argument("--device", default="cpu")
    args = parser.parse_args()
    try:
        request = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        engine = OpenChemIETextEngine(
            chemrxn_model_dir=args.chemrxn_model_dir,
            chemner_model=args.chemner_model,
            chemner_tokenizer_dir=args.chemner_tokenizer_dir,
            device=args.device,
        )
        sys.stdout.buffer.write(json.dumps(engine.extract(request), ensure_ascii=False).encode("utf-8"))
        return 0
    except Exception as exc:
        json.dump(
            {
                "status": "MODEL_INFERENCE_FAILED",
                "entities": [],
                "relations": [],
                "runtime": {"error_type": type(exc).__name__, "message": str(exc)[:500]},
            },
            sys.stdout,
            ensure_ascii=False,
        )
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
