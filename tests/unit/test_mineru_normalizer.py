from __future__ import annotations

import json
import shutil
from pathlib import Path

from PIL import Image

from chem_workflow.io import sha256_file
from chem_workflow.modules.document_parser.mineru_normalizer import (
    MinerURawOutputs,
    RenderedPage,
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
    assert scheme_page["captions"][0]["association_method"] == "READING_ORDER_PRECEDING"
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
