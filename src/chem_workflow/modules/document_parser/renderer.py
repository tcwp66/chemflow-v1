"""Deterministic, bounded PDF-page rendering for the document-layout adapter.

Rendering is deliberately separated from MinerU invocation and normalization.  It
creates only the explicitly requested page images and never performs OCR.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from PIL import Image

from chem_workflow.io import sha256_file
from chem_workflow.modules.document_parser.mineru_normalizer import RenderedPage


class PageRenderError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _resolve_executable(executable: str) -> str | None:
    candidate = Path(executable)
    if candidate.is_file():
        return str(candidate.resolve())
    resolved = shutil.which(executable)
    if resolved is None:
        return None
    return resolved


def _render_page_with_pymupdf(pdf_path: Path, page_number: int, image_path: Path, dpi: int) -> tuple[int, int]:
    """Optional fallback for environments without a working Poppler executable.

    PyMuPDF is not used for text extraction or OCR; its only role is page rasterization.
    It is deliberately imported lazily so Poppler-only deployments add no Python model
    dependency.
    """

    try:
        import fitz  # type: ignore[import-not-found]
    except ImportError as exc:
        raise PageRenderError(
            "PAGE_RENDERER_NOT_FOUND",
            "No working pdftoppm renderer was found and optional PyMuPDF is unavailable. Install Poppler or PyMuPDF.",
        ) from exc
    try:
        with fitz.open(pdf_path) as document:
            if page_number > document.page_count:
                raise PageRenderError("PAGE_NUMBER_OUT_OF_RANGE", f"PDF has {document.page_count} pages; requested page {page_number}.")
            page = document.load_page(page_number - 1)
            pixmap = page.get_pixmap(matrix=fitz.Matrix(dpi / 72.0, dpi / 72.0), alpha=False)
            pixmap.save(image_path)
            return pixmap.width, pixmap.height
    except PageRenderError:
        raise
    except Exception as exc:
        raise PageRenderError("PAGE_RENDER_FAILED", f"PyMuPDF could not render page {page_number}: {exc}") from exc


def render_pdf_pages(
    *,
    pdf_path: Path,
    page_numbers: tuple[int, ...],
    output_dir: Path,
    dpi: int,
    executable: str = "pdftoppm",
) -> dict[int, RenderedPage]:
    """Render selected one-indexed pages as stable PNG files.

    ``pdftoppm`` is used only as a renderer.  The caller must provide a bounded,
    deduplicated selection; a page-level subprocess makes accidental full-paper
    rendering impossible in this adapter.
    """

    if not pdf_path.is_file():
        raise PageRenderError("INPUT_PDF_NOT_FOUND", f"PDF input does not exist: {pdf_path}")
    if not page_numbers or any(page < 1 for page in page_numbers):
        raise PageRenderError("PAGE_SELECTION_REQUIRED", "At least one positive page number is required.")
    if dpi < 36 or dpi > 600:
        raise PageRenderError("INVALID_RENDER_DPI", "render DPI must be in the inclusive range 36..600.")

    renderer = _resolve_executable(executable)
    output_dir.mkdir(parents=True, exist_ok=True)
    rendered: dict[int, RenderedPage] = {}
    for page_number in sorted(set(page_numbers)):
        output_prefix = output_dir / f"page-{page_number:04d}"
        image_path = output_prefix.with_suffix(".png")
        rendered_with_poppler = False
        if renderer is not None:
            command = [
                renderer,
                "-f",
                str(page_number),
                "-l",
                str(page_number),
                "-r",
                str(dpi),
                "-png",
                "-singlefile",
                str(pdf_path.resolve()),
                str(output_prefix),
            ]
            try:
                completed = subprocess.run(command, capture_output=True, text=True, check=False, timeout=90)
            except subprocess.TimeoutExpired as exc:
                raise PageRenderError("PAGE_RENDER_TIMEOUT", f"Timed out while rendering page {page_number}.") from exc
            except OSError:
                completed = None
            else:
                rendered_with_poppler = completed.returncode == 0 and image_path.is_file()
        if not rendered_with_poppler:
            _render_page_with_pymupdf(pdf_path, page_number, image_path, dpi)
        try:
            with Image.open(image_path) as image:
                width, height = image.size
        except OSError as exc:
            raise PageRenderError("PAGE_RENDER_INVALID_IMAGE", f"Rendered page {page_number} is not a readable PNG.") from exc
        rendered[page_number] = RenderedPage(
            page_number=page_number,
            image_path=image_path.resolve(),
            image_sha256=sha256_file(image_path),
            width=width,
            height=height,
        )
    return rendered
