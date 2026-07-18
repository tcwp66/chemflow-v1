from __future__ import annotations

import shutil
from pathlib import Path

from PIL import Image, ImageDraw

from chem_workflow.modules.document_parser import MinerUDocumentParser, MinerUSettings
from chem_workflow.orchestration.run_context import RunContext
from chem_workflow.schemas.document_layout import DOCUMENT_LAYOUT_SCHEMA
from chem_workflow.schemas.common import validate_artifact
from chem_workflow.statuses.common import ModuleStatus


def _make_three_page_pdf(path: Path) -> None:
    pages = []
    labels = ["ordinary text page", "scheme and caption page", "substrate scope page"]
    for label in labels:
        image = Image.new("RGB", (600, 800), "white")
        ImageDraw.Draw(image).text((70, 80), label, fill="black")
        pages.append(image)
    pages[0].save(path, "PDF", save_all=True, append_images=pages[1:], resolution=72.0)


def _raw_fixture(tmp_path: Path) -> Path:
    source = Path(__file__).parents[1] / "fixtures" / "mineru_raw"
    target = tmp_path / "raw-mineru"
    target.mkdir()
    shutil.copy(source / "sample_content_list.json", target / "sample_content_list.json")
    shutil.copy(source / "sample_middle.json", target / "sample_middle.json")
    images = target / "images"
    images.mkdir()
    Image.new("RGB", (10, 10), "white").save(images / "scheme-page-2.png")
    Image.new("RGB", (10, 10), "white").save(images / "substrate-scope-page-3.png")
    return target


def test_adapter_creates_schema_valid_layout_and_visualizations(tmp_path, default_config):
    pdf_path = tmp_path / "three-pages.pdf"
    _make_three_page_pdf(pdf_path)
    context = RunContext("mineru-fixture", tmp_path / "run", default_config)
    adapter = MinerUDocumentParser(
        MinerUSettings(
            pdf_path=pdf_path,
            raw_output_path=_raw_fixture(tmp_path),
            page_numbers=(1, 2, 3),
            render_dpi=150,
        )
    )

    result = adapter.run(context=context, dependencies={}, input_fingerprint="fixture")

    assert result.status == ModuleStatus.REVIEW_REQUIRED, result.artifact["issues"]  # The fixture intentionally contains one retained unlocated block.
    validate_artifact(result.artifact, DOCUMENT_LAYOUT_SCHEMA)
    data = result.artifact["data"]
    assert Path(data["layout_json_path"]).is_file()
    assert len(data["pages"]) == 3
    for page in data["pages"]:
        assert Path(page["rendered_image_path"]).is_file()
        assert Path(page["visualization_path"]).is_file()
    assert data["pages"][1]["captions"][0]["associated_block_ids"] == [data["pages"][1]["figure_blocks"][0]["block_id"]]


def test_adapter_reports_missing_mineru_as_explicit_failure(tmp_path, default_config):
    pdf_path = tmp_path / "one-page.pdf"
    _make_three_page_pdf(pdf_path)
    context = RunContext("mineru-missing", tmp_path / "run", default_config)
    adapter = MinerUDocumentParser(
        MinerUSettings(pdf_path=pdf_path, page_numbers=(1,), mineru_executable="mineru-does-not-exist")
    )

    result = adapter.run(context=context, dependencies={}, input_fingerprint="missing")

    assert result.status == ModuleStatus.FAILED
    assert result.artifact["issues"][0]["code"] == "MINERU_EXECUTABLE_NOT_FOUND"
