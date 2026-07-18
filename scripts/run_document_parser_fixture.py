"""Create a small, inspectable document-layout adapter demonstration.

It uses a generated three-page PDF plus controlled MinerU-shaped JSON.  This is a
test/demo fixture only: it does not claim to be an actual MinerU model run.
"""

from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

from PIL import Image, ImageDraw

from chem_workflow.config import load_config
from chem_workflow.modules.document_parser import MinerUDocumentParser, MinerUSettings
from chem_workflow.orchestration.run_context import RunContext


def project_root() -> Path:
    return Path(__file__).resolve().parents[1]


def make_fixture_pdf(path: Path) -> None:
    labels = ["ordinary text page", "scheme and caption page", "substrate scope page"]
    pages = []
    for label in labels:
        image = Image.new("RGB", (600, 800), "white")
        ImageDraw.Draw(image).text((70, 80), label, fill="black")
        pages.append(image)
    pages[0].save(path, "PDF", save_all=True, append_images=pages[1:], resolution=72.0)


def prepare_raw_output(target: Path) -> None:
    source = project_root() / "tests" / "fixtures" / "mineru_raw"
    target.mkdir(parents=True, exist_ok=True)
    for filename in ("sample_content_list.json", "sample_middle.json"):
        shutil.copy(source / filename, target / filename)
    images = target / "images"
    images.mkdir(exist_ok=True)
    Image.new("RGB", (10, 10), "white").save(images / "scheme-page-2.png")
    Image.new("RGB", (10, 10), "white").save(images / "substrate-scope-page-3.png")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", type=Path, default=project_root() / "runs")
    parser.add_argument("--run-id", default="document-layout-fixture")
    args = parser.parse_args()
    run_dir = (args.output_root / args.run_id).resolve()
    input_dir = run_dir / "fixture_input"
    input_dir.mkdir(parents=True, exist_ok=True)
    pdf_path = input_dir / "three-page-layout-fixture.pdf"
    make_fixture_pdf(pdf_path)
    raw_dir = input_dir / "mineru_raw"
    prepare_raw_output(raw_dir)
    context = RunContext(
        run_id=args.run_id,
        run_dir=run_dir,
        config=load_config(project_root() / "config" / "default.yaml"),
    )
    result = MinerUDocumentParser(
        MinerUSettings(pdf_path=pdf_path, raw_output_path=raw_dir, page_numbers=(1, 2, 3))
    ).run(context=context, dependencies={}, input_fingerprint="fixture-document-layout-v1")
    print(
        json.dumps(
            {
                "status": result.status.value,
                "layout_json_path": result.artifact["data"]["layout_json_path"],
                "visualizations": [page["visualization_path"] for page in result.artifact["data"]["pages"]],
                "issues": result.artifact["issues"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0 if result.status.value in {"SUCCESS", "REVIEW_REQUIRED"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
