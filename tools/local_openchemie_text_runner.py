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
from pathlib import Path
from types import SimpleNamespace
from typing import Any


def _sentences(text: str) -> list[str]:
    return [sentence.strip() for sentence in re.split(r"(?<=[.!?])\s+", text) if sentence.strip()]


def _chemner_candidates(text: str, model_path: Path, tokenizer_dir: Path, device: str) -> list[dict[str, object]]:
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


def _chemrxn_candidates(text: str, model_dir: Path, device: str) -> tuple[list[dict[str, object]], bool]:
    from chemrxnextractor import RxnExtractor

    sentences = _sentences(text)
    if not sentences:
        return [], False
    extractor = RxnExtractor(str(model_dir), use_cuda=device.startswith("cuda"))
    pooler_restored = _restore_legacy_role_pooler(extractor, model_dir)
    raw = extractor.get_reactions(sentences)
    return [
        {"source": "ChemRxnExtractor", "sentence": sentence, "sentence_index": index, "raw_relation": relation}
        for index, (sentence, relation) in enumerate(zip(sentences, raw))
        if relation
    ], pooler_restored


def main() -> int:
    parser = argparse.ArgumentParser(description="OpenChemIE candidate-only text-block runner")
    parser.add_argument("--chemrxn-model-dir", type=Path, required=True)
    parser.add_argument("--chemner-model", type=Path, default=None)
    parser.add_argument("--chemner-tokenizer-dir", type=Path, default=None)
    parser.add_argument("--chemner-backbone-repo", default="dmis-lab/biobert-large-cased-v1.1")
    parser.add_argument("--device", default="cpu")
    args = parser.parse_args()
    try:
        request = json.load(sys.stdin)
        block_id = request["block_id"]
        text = request["text"]
        if not isinstance(block_id, str) or not isinstance(text, str) or not text.strip():
            raise ValueError("stdin JSON requires non-empty string fields block_id and text.")
        if not args.chemrxn_model_dir.is_dir():
            raise FileNotFoundError(f"ChemRxnExtractor model directory is unavailable: {args.chemrxn_model_dir}")
        if args.chemner_model is not None:
            if not args.chemner_model.is_file():
                json.dump({"status": "CHEMNER_CHECKPOINT_MISSING", "entities": [], "relations": [], "runtime": {"checkpoint_path": str(args.chemner_model)}}, sys.stdout, ensure_ascii=False)
                return 0
            if args.chemner_tokenizer_dir is None:
                json.dump({"status": "CHEMNER_TOKENIZER_UNCONFIGURED", "entities": [], "relations": [], "runtime": {}}, sys.stdout, ensure_ascii=False)
                return 0
            required_assets = [args.chemner_tokenizer_dir / filename for filename in ("config.json", "vocab.txt")]
            missing_assets = [str(path) for path in required_assets if not path.is_file()]
            if missing_assets:
                json.dump({"status": "CHEMNER_TOKENIZER_ASSETS_MISSING", "entities": [], "relations": [], "runtime": {"tokenizer_dir": str(args.chemner_tokenizer_dir), "missing_assets": missing_assets}}, sys.stdout, ensure_ascii=False)
                return 0
            # ChemNER must never silently download a backbone during a pipeline run.
            os.environ["HF_HUB_OFFLINE"] = "1"
            os.environ["TRANSFORMERS_OFFLINE"] = "1"
            entities = _chemner_candidates(text, args.chemner_model, args.chemner_tokenizer_dir, args.device)
        else:
            entities = []
        relations, pooler_restored = _chemrxn_candidates(text, args.chemrxn_model_dir, args.device)
        json.dump(
            {
                "status": "CANDIDATES_AVAILABLE",
                "entities": entities,
                "relations": relations,
                "runtime": {
                    "block_id": block_id,
                    "chemner_enabled": args.chemner_model is not None,
                    "chemrxn_model_dir": str(args.chemrxn_model_dir),
                    "legacy_role_pooler_restored": pooler_restored,
                    "device": args.device,
                },
            },
            sys.stdout,
            ensure_ascii=False,
        )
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
