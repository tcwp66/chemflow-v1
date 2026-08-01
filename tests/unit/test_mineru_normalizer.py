from __future__ import annotations

import json
import shutil
from pathlib import Path

from PIL import Image

import chem_workflow.modules.document_parser.mineru_normalizer as normalizer_module
from chem_workflow.io import sha256_file
from chem_workflow.modules.document_parser.mineru_normalizer import (
    MinerURawOutputs,
    RenderedPage,
    _caption_association,
    _scheme_group_association,
    normalize_mineru_outputs,
)


def _fixture_root(tmp_path: Path) -> Path:
    root = tmp_path / "mineru"
    root.mkdir()
    source = Path(__file__).parents[1] / "fixtures" / "mineru_raw"
    shutil.copy(source / "sample_content_list.json", root / "sample_content_list.json")
    shutil.copy(source / "sample_middle.json", root / "sample_middle.json")
    return root


def _rendered_pages(tmp_path: Path) -> dict[int, RenderedPage]:
    result: dict[int, RenderedPage] = {}
    for page_number in (1, 2, 3):
        path = tmp_path / f"page-{page_number}.png"
        Image.new("RGB", (1200, 1600), "white").save(path)
        result[page_number] = RenderedPage(page_number, path, sha256_file(path), 1200, 1600)
    return result


def test_normalizer_preserves_order_caption_association_and_unlocated_blocks(tmp_path):
    raw_root = _fixture_root(tmp_path)
    pdf_path = tmp_path / "paper.pdf"
    pdf_path.write_bytes(b"fixture-pdf")
    raw_outputs = MinerURawOutputs(raw_root / "sample_content_list.json", raw_root / "sample_middle.json", None)
    data, issues = normalize_mineru_outputs(
        pdf_path=pdf_path,
        source_sha256=sha256_file(pdf_path),
        raw_outputs=raw_outputs,
        raw_root=raw_root,
        page_numbers=(1, 2, 3),
        rendered_pages=_rendered_pages(tmp_path),
        layout_json_path=tmp_path / "document_layout.json",
        parse_backend={"kind": "TEST"},
    )

    first_page = data["pages"][0]
    assert [block["content"] for block in first_page["text_blocks"]] == [
        "Introduction text in the native PDF reading order.",
        "A second native text block remains distinct.",
    ]
    scheme_page = data["pages"][1]
    assert scheme_page["captions"][0]["associated_block_ids"] == [scheme_page["figure_blocks"][0]["block_id"]]
    assert scheme_page["captions"][0]["association_method"] == "SPATIAL_NEAREST"
    scope_page = data["pages"][2]
    assert scope_page["unlocated_blocks"][0]["content"] == "An unlocated raw block is retained rather than discarded."
    assert scope_page["coordinate_system"]["canonical_to_rendered"] == {"scale_x": 2.0, "scale_y": 2.0}
    assert any(issue["code"] == "MINERU_BLOCK_BBOX_MISSING" for issue in issues)


def test_normalizer_is_stable_for_same_inputs(tmp_path):
    raw_root = _fixture_root(tmp_path)
    pdf_path = tmp_path / "paper.pdf"
    pdf_path.write_bytes(b"fixture-pdf")
    raw_outputs = MinerURawOutputs(raw_root / "sample_content_list.json", raw_root / "sample_middle.json", None)
    kwargs = {
        "pdf_path": pdf_path,
        "source_sha256": sha256_file(pdf_path),
        "raw_outputs": raw_outputs,
        "raw_root": raw_root,
        "page_numbers": (3, 1, 2, 2),
        "rendered_pages": _rendered_pages(tmp_path),
        "layout_json_path": tmp_path / "document_layout.json",
        "parse_backend": {"kind": "TEST"},
    }
    first, first_issues = normalize_mineru_outputs(**kwargs)
    second, second_issues = normalize_mineru_outputs(**kwargs)
    assert first == second
    assert first_issues == second_issues


def test_normalizer_converts_new_mineru_content_list_canvas_1000(tmp_path):
    raw_root = tmp_path / "mineru"
    raw_root.mkdir()
    (raw_root / "article_content_list.json").write_text(
        json.dumps([{"page_idx": 0, "type": "text", "bbox": [100, 100, 900, 900], "text": "canvas block"}]),
        encoding="utf-8",
    )
    (raw_root / "article_middle.json").write_text(
        json.dumps({"pdf_info": [{"page_idx": 0, "page_size": [595, 790]}]}),
        encoding="utf-8",
    )
    pdf_path = tmp_path / "paper.pdf"
    pdf_path.write_bytes(b"fixture-pdf")
    image_path = tmp_path / "page-1.png"
    Image.new("RGB", (1190, 1580), "white").save(image_path)
    data, _ = normalize_mineru_outputs(
        pdf_path=pdf_path,
        source_sha256=sha256_file(pdf_path),
        raw_outputs=MinerURawOutputs(raw_root / "article_content_list.json", raw_root / "article_middle.json", None),
        raw_root=raw_root,
        page_numbers=(1,),
        rendered_pages={1: RenderedPage(1, image_path, sha256_file(image_path), 1190, 1580)},
        layout_json_path=tmp_path / "document_layout.json",
        parse_backend={"kind": "TEST"},
    )

    page = data["pages"][0]
    assert page["coordinate_system"]["raw_coordinate_space"] == "MINERU_CONTENT_LIST_CANVAS_1000"
    assert page["text_blocks"][0]["raw_bbox"] == [100.0, 100.0, 900.0, 900.0]
    assert page["text_blocks"][0]["bbox"] == [59.5, 79.0, 535.5, 711.0]


def test_normalizer_maps_selected_range_relative_page_indexes_back_to_source_pages(tmp_path):
    raw_root = tmp_path / "mineru"
    raw_root.mkdir()
    content_path = raw_root / "article_content_list.json"
    middle_path = raw_root / "article_middle.json"
    content_path.write_text(
        json.dumps([{"page_idx": 0, "type": "text", "bbox": [100, 100, 900, 900], "text": "source page four"}]),
        encoding="utf-8",
    )
    middle_path.write_text(
        json.dumps({"pdf_info": [{"page_idx": 0, "page_size": [595, 790]}]}),
        encoding="utf-8",
    )
    pdf_path = tmp_path / "paper.pdf"
    pdf_path.write_bytes(b"fixture-pdf")
    rendered_path = tmp_path / "page-4.png"
    Image.new("RGB", (1190, 1580), "white").save(rendered_path)

    data, _ = normalize_mineru_outputs(
        pdf_path=pdf_path,
        source_sha256=sha256_file(pdf_path),
        raw_outputs=MinerURawOutputs(content_path, middle_path, None),
        raw_root=raw_root,
        page_numbers=(4,),
        rendered_pages={4: RenderedPage(4, rendered_path, sha256_file(rendered_path), 1190, 1580)},
        layout_json_path=tmp_path / "document_layout.json",
        parse_backend={"kind": "TEST"},
    )

    page = data["pages"][0]
    assert page["page_number"] == 4
    assert page["raw_page_index"] == 0
    assert page["text_blocks"][0]["source_locator"]["raw_page_index"] == 0
    assert data["parse_backend"]["raw_page_index_mapping"] == [
        {"source_page_number": 4, "raw_page_index": 0, "strategy": "SELECTED_RANGE_ZERO_BASED"}
    ]


def test_caption_association_uses_direct_spatial_evidence_before_flattened_reading_order():
    figures = [
        {"block_id": "left-scheme", "reading_order_index": 0, "bbox": [50.0, 50.0, 290.0, 570.0]},
        {"block_id": "right-scheme", "reading_order_index": 2, "bbox": [305.0, 50.0, 545.0, 485.0]},
    ]
    left_caption = {"reading_order_index": 15, "bbox": [49.0, 583.0, 291.0, 635.0]}
    right_caption = {"reading_order_index": 14, "bbox": [302.0, 493.0, 543.0, 646.0]}

    assert _caption_association(left_caption, figures) == (["left-scheme"], "SPATIAL_NEAREST", "MATCHED")
    assert _caption_association(right_caption, figures) == (["right-scheme"], "SPATIAL_NEAREST", "MATCHED")


def test_scheme_caption_assembles_only_an_explicit_stacked_figure_group():
    figures = [
        {"block_id": "scheme-1a", "block_type": "FIGURE", "reading_order_index": 1, "bbox": [50.0, 70.0, 290.0, 120.0]},
        {"block_id": "scheme-1b", "block_type": "FIGURE", "reading_order_index": 2, "bbox": [50.0, 140.0, 290.0, 185.0]},
        {"block_id": "scheme-1c", "block_type": "FIGURE", "reading_order_index": 3, "bbox": [50.0, 208.0, 290.0, 360.0]},
        {"block_id": "separate-figure", "block_type": "FIGURE", "reading_order_index": 4, "bbox": [330.0, 208.0, 560.0, 360.0]},
    ]
    caption = {"content": "Scheme 1. Overview and mechanism.", "reading_order_index": 5, "bbox": [49.0, 370.0, 245.0, 392.0]}

    associated, method, status = _caption_association(caption, figures)
    assert (associated, method, status) == (["scheme-1c"], "SPATIAL_NEAREST", "MATCHED")
    grouped, group_method = _scheme_group_association(
        caption=caption,
        candidates=figures,
        associated_ids=associated,
        association_method=method,
    )

    assert grouped == ["scheme-1a", "scheme-1b", "scheme-1c"]
    assert group_method == "SCHEME_GROUP_SPATIAL"


def test_normalizer_recovers_nested_middle_caption_and_associates_figure(tmp_path):
    raw_root = tmp_path / "mineru"
    raw_root.mkdir()
    (raw_root / "article_content_list.json").write_text(
        json.dumps([{"page_idx": 0, "type": "image", "bbox": [100, 100, 900, 600], "img_path": "figure.png"}]),
        encoding="utf-8",
    )
    (raw_root / "article_middle.json").write_text(
        json.dumps(
            {
                "pdf_info": [
                    {
                        "page_idx": 0,
                        "page_size": [595, 790],
                        "preproc_blocks": [
                            {
                                "type": "text",
                                "blocks": [
                                    {
                                        "type": "image_caption",
                                        "bbox": [60, 500, 400, 530],
                                        "lines": [{"spans": [{"type": "text", "content": "Scheme 1. Nested caption."}]}],
                                    }
                                ],
                            }
                        ],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    pdf_path = tmp_path / "paper.pdf"
    pdf_path.write_bytes(b"fixture-pdf")
    image_path = tmp_path / "page-1.png"
    Image.new("RGB", (1190, 1580), "white").save(image_path)
    data, _ = normalize_mineru_outputs(
        pdf_path=pdf_path,
        source_sha256=sha256_file(pdf_path),
        raw_outputs=MinerURawOutputs(raw_root / "article_content_list.json", raw_root / "article_middle.json", None),
        raw_root=raw_root,
        page_numbers=(1,),
        rendered_pages={1: RenderedPage(1, image_path, sha256_file(image_path), 1190, 1580)},
        layout_json_path=tmp_path / "document_layout.json",
        parse_backend={"kind": "TEST"},
    )

    page = data["pages"][0]
    assert len(page["captions"]) == 1
    assert page["captions"][0]["content"] == "Scheme 1. Nested caption."
    assert page["captions"][0]["raw_coordinate_space"] == "MINERU_PAGE"
    assert page["captions"][0]["associated_block_ids"] == [page["figure_blocks"][0]["block_id"]]


def test_normalizer_resolves_mineru_image_relative_to_content_list_directory(tmp_path):
    raw_root = tmp_path / "mineru"
    content_dir = raw_root / "paper" / "auto"
    image_dir = content_dir / "images"
    image_dir.mkdir(parents=True)
    expected_image = image_dir / "scheme.jpg"
    Image.new("RGB", (32, 16), "white").save(expected_image)
    content_path = content_dir / "article_content_list.json"
    content_path.write_text(
        json.dumps([{"page_idx": 0, "type": "image", "bbox": [60, 70, 540, 380], "img_path": "images/scheme.jpg"}]),
        encoding="utf-8",
    )
    middle_path = content_dir / "article_middle.json"
    middle_path.write_text(json.dumps({"pdf_info": [{"page_idx": 0, "page_size": [595, 790]}]}), encoding="utf-8")
    pdf_path = tmp_path / "paper.pdf"
    pdf_path.write_bytes(b"fixture-pdf")
    rendered_path = tmp_path / "page-1.png"
    Image.new("RGB", (1190, 1580), "white").save(rendered_path)

    data, issues = normalize_mineru_outputs(
        pdf_path=pdf_path,
        source_sha256=sha256_file(pdf_path),
        raw_outputs=MinerURawOutputs(content_path, middle_path, None),
        raw_root=raw_root,
        page_numbers=(1,),
        rendered_pages={1: RenderedPage(1, rendered_path, sha256_file(rendered_path), 1190, 1580)},
        layout_json_path=tmp_path / "document_layout.json",
        parse_backend={"kind": "TEST"},
    )

    figure = data["pages"][0]["figure_blocks"][0]
    assert Path(figure["image_path"]) == expected_image.resolve()
    assert not any(issue["code"] == "MINERU_FIGURE_IMAGE_ASSET_MISSING" for issue in issues)


def test_mineru_343_synthetic_auto_and_ocr_normalize_without_losing_text_or_images(tmp_path):
    """Replay a synthetic MinerU 3.4.3 fixture through both parse modes.

    The fixture does not invoke the MinerU executable.  A Unicode source path
    ensures the adapter does not depend on an ASCII-only filesystem location.
    """

    fixture_root = Path(__file__).parents[1] / "fixtures" / "mineru_3_4_3" / "synthetic_p4"
    pdf_path = tmp_path / "输入-真实文献.pdf"
    pdf_path.write_bytes(b"genuine-raw-normalizer-regression")
    rendered_path = tmp_path / "第4页.png"
    Image.new("RGB", (1190, 1682), "white").save(rendered_path)

    for mode in ("auto", "ocr"):
        raw_root = tmp_path / f"原始输出-{mode}"
        shutil.copytree(fixture_root / mode, raw_root)
        output_dir = tmp_path / f"归一化-{mode}"
        output_dir.mkdir()
        data, issues = normalize_mineru_outputs(
            pdf_path=pdf_path,
            source_sha256=sha256_file(pdf_path),
            raw_outputs=MinerURawOutputs(raw_root / "content_list.json", raw_root / "middle.json", None),
            raw_root=raw_root,
            page_numbers=(4,),
            rendered_pages={4: RenderedPage(4, rendered_path, sha256_file(rendered_path), 1190, 1682)},
            layout_json_path=output_dir / "document_layout.json",
            parse_backend={"kind": "MINERU_PRECOMPUTED_OUTPUT", "method": mode},
        )

        page = data["pages"][0]
        assert data["normalization"]["content_list_adapter"] == "mineru-3.4.3-content-list-adapter"
        assert data["normalization"]["mineru_version"] == "3.4.3"
        assert data["normalization"]["parse_mode"] == mode
        assert data["normalization"]["raw_valid_counts"] == {"text": 2, "image": 2}
        assert len(page["figure_blocks"]) == 2
        assert len(page["captions"]) == 2
        assert len(page["text_blocks"]) >= 2
        assert all(record["format_version"] == "MINERU_CONTENT_LIST_3_4_3" for record in data["raw_mineru_outputs"])
        assert all(record["mineru_version"] == "3.4.3" for record in data["raw_mineru_outputs"])
        assert Path(data["normalizer_unmapped_blocks_path"]).is_file()
        sidecar = json.loads(Path(data["normalizer_unmapped_blocks_path"]).read_text(encoding="utf-8"))
        assert sidecar["unmapped_blocks"] == []
        assert not any(issue["code"] == "NORMALIZER_COMPATIBILITY_FAILURE" for issue in issues)


def test_normalizer_records_unknown_fields_and_block_types_in_unmapped_sidecar(tmp_path):
    raw_root = tmp_path / "raw"
    raw_root.mkdir()
    (raw_root / "content_list.json").write_text(
        json.dumps(
            [
                {"page_idx": 0, "type": "text", "bbox": [10, 10, 100, 30], "text": "kept", "future_field": {"v": 1}},
                {"page_idx": 0, "type": "new_visual_kind", "bbox": [10, 40, 100, 80], "content": "must not become text"},
            ]
        ),
        encoding="utf-8",
    )
    (raw_root / "middle.json").write_text(json.dumps({"_version_name": "3.4.3", "pdf_info": [{"page_idx": 0, "page_size": [595, 790]}]}), encoding="utf-8")
    pdf_path = tmp_path / "paper.pdf"
    pdf_path.write_bytes(b"fixture-pdf")
    rendered_path = tmp_path / "page.png"
    Image.new("RGB", (1190, 1580), "white").save(rendered_path)
    output_dir = tmp_path / "output"
    output_dir.mkdir()

    data, _ = normalize_mineru_outputs(
        pdf_path=pdf_path,
        source_sha256=sha256_file(pdf_path),
        raw_outputs=MinerURawOutputs(raw_root / "content_list.json", raw_root / "middle.json", None),
        raw_root=raw_root,
        page_numbers=(1,),
        rendered_pages={1: RenderedPage(1, rendered_path, sha256_file(rendered_path), 1190, 1580)},
        layout_json_path=output_dir / "document_layout.json",
        parse_backend={"kind": "TEST", "method": "ocr"},
    )

    sidecar = json.loads(Path(data["normalizer_unmapped_blocks_path"]).read_text(encoding="utf-8"))
    assert {row["reason"] for row in sidecar["unmapped_blocks"]} == {"UNRECOGNIZED_BLOCK_FIELDS", "UNRECOGNIZED_BLOCK_TYPE"}
    assert any(row["unrecognized_fields"] == ["future_field"] for row in sidecar["unmapped_blocks"])
    assert any(row["raw_type"] == "new_visual_kind" for row in sidecar["unmapped_blocks"])


def test_normalizer_returns_compatibility_failure_when_valid_raw_classes_are_lost(tmp_path, monkeypatch):
    raw_root = tmp_path / "raw"
    raw_root.mkdir()
    (raw_root / "content_list.json").write_text(
        json.dumps(
            [
                {"page_idx": 0, "type": "text", "bbox": [10, 10, 100, 30], "text": "source text"},
                {"page_idx": 0, "type": "image", "bbox": [10, 40, 100, 140], "img_path": "figure.png"},
            ]
        ),
        encoding="utf-8",
    )
    (raw_root / "middle.json").write_text(json.dumps({"_version_name": "3.4.3", "pdf_info": [{"page_idx": 0, "page_size": [595, 790]}]}), encoding="utf-8")
    pdf_path = tmp_path / "paper.pdf"
    pdf_path.write_bytes(b"fixture-pdf")
    rendered_path = tmp_path / "page.png"
    Image.new("RGB", (1190, 1580), "white").save(rendered_path)
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    monkeypatch.setattr(normalizer_module, "normalize_block_type", lambda raw_type, adapter: None)

    data, issues = normalize_mineru_outputs(
        pdf_path=pdf_path,
        source_sha256=sha256_file(pdf_path),
        raw_outputs=MinerURawOutputs(raw_root / "content_list.json", raw_root / "middle.json", None),
        raw_root=raw_root,
        page_numbers=(1,),
        rendered_pages={1: RenderedPage(1, rendered_path, sha256_file(rendered_path), 1190, 1580)},
        layout_json_path=output_dir / "document_layout.json",
        parse_backend={"kind": "TEST", "method": "ocr"},
    )

    assert data["normalization"]["raw_valid_counts"] == {"text": 1, "image": 1}
    assert data["normalization"]["normalized_counts"]["text"] == 0
    assert data["normalization"]["normalized_counts"]["image"] == 0
    assert any(issue["code"] == "NORMALIZER_COMPATIBILITY_FAILURE" and issue["severity"] == "ERROR" for issue in issues)
