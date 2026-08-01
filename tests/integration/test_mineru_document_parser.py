from __future__ import annotations

import shutil
from pathlib import Path

from PIL import Image, ImageDraw

import chem_workflow.modules.document_parser.mineru_adapter as mineru_adapter_module
from chem_workflow.modules.document_parser import MinerUDocumentParser, MinerUSettings
from chem_workflow.io import sha256_file
from chem_workflow.io import load_json
from chem_workflow.orchestration.checkpoint import run_external_stage
from chem_workflow.orchestration.run_context import RunContext
from chem_workflow.orchestration.schema_audit import FrozenSchemaAuditor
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


def _make_four_page_pdf(path: Path) -> None:
    pages = []
    for index in range(1, 5):
        image = Image.new("RGB", (600, 800), "white")
        ImageDraw.Draw(image).text((70, 80), f"bounded page {index}", fill="black")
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

    result = run_external_stage(
        context=context,
        module=adapter,
        explicit_inputs={"pdf": pdf_path, "mineru_output": adapter.settings.raw_output_path},
    )

    assert result.status == ModuleStatus.REVIEW_REQUIRED, result.artifact["issues"]  # The fixture intentionally contains one retained unlocated block.
    validate_artifact(result.artifact, DOCUMENT_LAYOUT_SCHEMA)
    data = result.artifact["data"]
    layout_path = Path(data["layout_json_path"])
    assert layout_path.is_file()
    assert Path(data["normalizer_unmapped_blocks_path"]).is_file()
    envelope = load_json(layout_path)
    validate_artifact(envelope, DOCUMENT_LAYOUT_SCHEMA)
    assert envelope["data"] == data
    assert Path(layout_path.parent / "document_layout.payload.json").is_file()
    audit = FrozenSchemaAuditor(Path(__file__).resolve().parents[2] / "config" / "schema_freeze.yaml")
    assert audit.inspect("document_layout", layout_path)["passed"] is True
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


def test_adapter_stages_a_short_hash_bound_mineru_input_without_touching_source(tmp_path):
    source = tmp_path / ("publication-title-" * 5 + ".pdf")
    source.write_bytes(b"not-a-real-pdf-but-a-stable-input")
    adapter = MinerUDocumentParser(MinerUSettings(pdf_path=source, page_numbers=(1,)))

    staged = adapter._stage_mineru_input(source, sha256_file(source), tmp_path / "run" / "artifacts" / "document_parser")
    reused = adapter._stage_mineru_input(source, sha256_file(source), tmp_path / "run" / "artifacts" / "document_parser")

    staged_path = Path(staged["staged_path"])
    assert staged_path.is_file()
    assert len(staged_path.name) < 40
    assert staged["source_path"] == str(source)
    assert staged["source_sha256"] == sha256_file(source)
    assert sha256_file(staged_path) == sha256_file(source)
    assert staged["materialization"] in {"HARDLINK", "COPY"}
    assert reused["materialization"] == "REUSED"
    assert source.read_bytes() == b"not-a-real-pdf-but-a-stable-input"


def test_adapter_accepts_complete_raw_output_when_only_managed_service_shutdown_fails(tmp_path, monkeypatch):
    source = tmp_path / "source.pdf"
    source.write_bytes(b"fixture-pdf")
    executable = tmp_path / "mineru.exe"
    executable.write_bytes(b"fixture-executable")
    raw_root = _raw_fixture(tmp_path)

    class ControlledPopen:
        def __init__(self, command, *, stdout, stderr, **kwargs):
            del command, stderr, kwargs
            stdout.write("WARNING Managed MinerU process 123 did not exit after forceful stop.\n")

        def wait(self, timeout):
            del timeout
            return 1

        def kill(self):
            raise AssertionError("complete output path must not be killed")

    monkeypatch.setattr(mineru_adapter_module.subprocess, "Popen", ControlledPopen)
    adapter = MinerUDocumentParser(MinerUSettings(pdf_path=source, page_numbers=(1,), mineru_executable=str(executable)))

    returned_root, backend = adapter._invoke_mineru(raw_root, (1,), source)

    assert returned_root == raw_root
    assert backend["cli_returncode"] == 1
    assert backend["cli_exit_policy"] == "COMPLETE_OUTPUT_AFTER_SERVICE_SHUTDOWN_FAILURE"
    assert Path(backend["cli_diagnostic_log_paths"]["stdout"]).is_file()


def test_synthetic_mineru_343_replay_publishes_schema_auditable_envelope_for_auto_and_ocr(tmp_path, default_config):
    fixture_root = Path(__file__).parents[1] / "fixtures" / "mineru_3_4_3" / "synthetic_p4"
    audit = FrozenSchemaAuditor(Path(__file__).resolve().parents[2] / "config" / "schema_freeze.yaml")

    for mode in ("auto", "ocr"):
        pdf_path = tmp_path / f"真实输入-{mode}.pdf"
        _make_four_page_pdf(pdf_path)
        raw_root = tmp_path / f"真实原始输出-{mode}"
        shutil.copytree(fixture_root / mode, raw_root)
        context = RunContext(f"mineru-343-{mode}", tmp_path / f"run-{mode}", default_config)
        adapter = MinerUDocumentParser(
            MinerUSettings(
                pdf_path=pdf_path,
                raw_output_path=raw_root,
                page_numbers=(4,),
                render_dpi=100,
                mineru_method=mode,
            )
        )

        result = run_external_stage(
            context=context,
            module=adapter,
            explicit_inputs={"pdf": pdf_path, "mineru_output": raw_root},
        )

        assert result.status == ModuleStatus.REVIEW_REQUIRED, result.artifact["issues"]
        validate_artifact(result.artifact, DOCUMENT_LAYOUT_SCHEMA)
        layout_path = Path(result.artifact["data"]["layout_json_path"])
        assert layout_path.is_file()
        envelope = load_json(layout_path)
        validate_artifact(envelope, DOCUMENT_LAYOUT_SCHEMA)
        assert envelope["status"] == ModuleStatus.REVIEW_REQUIRED.value
        assert envelope["data"]["normalization"]["raw_valid_counts"] == {"text": 2, "image": 2}
        assert envelope["metrics"]["figure_block_count"] == 2
        assert envelope["metrics"]["false_release_count"] == 0
        assert audit.inspect("document_layout", layout_path)["passed"] is True
