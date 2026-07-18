"""Explicit ChemNER asset preflight and provisioning; never run from a stage."""

from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path


DEFAULT_CHECKPOINT_REPO = "Ozymandias314/ChemNERckpt"
DEFAULT_BACKBONE_REPO = "dmis-lab/biobert-large-cased-v1.1"
# BioBERT publishes the WordPiece vocabulary and model config; the other
# tokenizer metadata files are not present in every revision and are optional
# for ``AutoTokenizer`` with a local BERT vocab.
TOKENIZER_ASSETS = ("config.json", "vocab.txt")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _default_model_root() -> Path:
    return Path(__file__).resolve().parents[1] / "var" / "models" / "OpenChemIE"


def _check(*, checkpoint: Path, checkpoint_repo: str, tokenizer_dir: Path, backbone_repo: str) -> dict[str, object]:
    checkpoint_state: dict[str, object]
    if checkpoint.is_file():
        checkpoint_state = {"status": "AVAILABLE", "path": str(checkpoint.resolve()), "size_bytes": checkpoint.stat().st_size, "sha256": _sha256(checkpoint)}
    else:
        checkpoint_state = {"status": "CHEMNER_CHECKPOINT_MISSING", "path": str(checkpoint.resolve()), "repo_id": checkpoint_repo}
    missing_assets = [str(tokenizer_dir / filename) for filename in TOKENIZER_ASSETS if not (tokenizer_dir / filename).is_file()]
    backbone_state: dict[str, object] = (
        {"status": "AVAILABLE", "repo_id": backbone_repo, "tokenizer_dir": str(tokenizer_dir.resolve())}
        if not missing_assets
        else {"status": "CHEMNER_TOKENIZER_ASSETS_MISSING", "repo_id": backbone_repo, "tokenizer_dir": str(tokenizer_dir.resolve()), "missing_assets": missing_assets}
    )
    status = "AVAILABLE" if checkpoint_state["status"] == "AVAILABLE" and backbone_state["status"] == "AVAILABLE" else "MISSING_ASSETS"
    return {"status": status, "checkpoint": checkpoint_state, "backbone": backbone_state}


def main() -> int:
    parser = argparse.ArgumentParser(description="Explicit local provisioning for ChemNER model assets")
    parser.add_argument("--model-root", type=Path, default=_default_model_root())
    parser.add_argument("--checkpoint-repo", default=DEFAULT_CHECKPOINT_REPO)
    parser.add_argument("--backbone-repo", default=DEFAULT_BACKBONE_REPO)
    parser.add_argument("--download", action="store_true", help="Download missing assets from Hugging Face into the declared local model root")
    args = parser.parse_args()

    model_root = args.model_root.resolve()
    checkpoint = model_root / "ChemNER" / "best.ckpt"
    tokenizer_dir = model_root / "biobert-large-cased-v1.1"
    download_error: dict[str, str] | None = None
    if args.download:
        try:
            from huggingface_hub import hf_hub_download, snapshot_download

            checkpoint.parent.mkdir(parents=True, exist_ok=True)
            if not checkpoint.is_file():
                hf_hub_download(repo_id=args.checkpoint_repo, filename="best.ckpt", local_dir=checkpoint.parent)
            tokenizer_dir.mkdir(parents=True, exist_ok=True)
            for filename in TOKENIZER_ASSETS:
                if not (tokenizer_dir / filename).is_file():
                    hf_hub_download(repo_id=args.backbone_repo, filename=filename, local_dir=tokenizer_dir)
        except Exception as exc:
            download_error = {"error_type": type(exc).__name__, "message": str(exc)[:500]}

    report = _check(
        checkpoint=checkpoint,
        checkpoint_repo=args.checkpoint_repo,
        tokenizer_dir=tokenizer_dir,
        backbone_repo=args.backbone_repo,
    )
    report["checked_at"] = datetime.now(timezone.utc).isoformat()
    report["model_root"] = str(model_root)
    if download_error is not None:
        report["download_error"] = download_error
    if report["status"] == "AVAILABLE":
        manifest = model_root / "ChemNER" / "checkpoint_manifest.json"
        manifest.write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        report["manifest_path"] = str(manifest)
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if report["status"] == "AVAILABLE" else 2


if __name__ == "__main__":
    raise SystemExit(main())
