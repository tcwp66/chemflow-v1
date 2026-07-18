"""MinerU boundary adapter: PDF + declared MinerU outputs -> document layout JSON.

This module owns process invocation, page rendering, normalization, and diagnostic
artifacts.  It intentionally has no chemical semantics or OCR/OCSR responsibilities.
"""

from __future__ import annotations

import shutil
import subprocess
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from chem_workflow.interfaces.base_module import ModuleExecution
from chem_workflow.io import atomic_write_json, sha256_file
from chem_workflow.modules.document_parser.contract import DocumentParserModule
from chem_workflow.modules.document_parser.mineru_normalizer import (
    MinerUOutputError,
    discover_mineru_outputs,
    normalize_mineru_outputs,
)
from chem_workflow.modules.document_parser.renderer import PageRenderError, render_pdf_pages
from chem_workflow.modules.document_parser.visualize import LayoutVisualizationError, render_layout_overlays
from chem_workflow.statuses.common import ModuleStatus


@dataclass(frozen=True)
class MinerUSettings:
    pdf_path: Path
    page_numbers: tuple[int, ...]
    raw_output_path: Path | None = None
    render_dpi: int = 150
    mineru_executable: str = "mineru"
    mineru_backend: str = "pipeline"
    mineru_method: str = "auto"
    mineru_config_path: Path | None = None
    pdftoppm_executable: str = "pdftoppm"
    render_visualization: bool = True
    extra_mineru_arguments: tuple[str, ...] = field(default_factory=tuple)


class MinerUDocumentParser(DocumentParserModule):
    """Stable adapter that creates one explicit artifact tree beneath ``RunContext``."""

    def __init__(self, settings: MinerUSettings) -> None:
        self.settings = settings

    def _artifact_root(self, context) -> Path:
        return context.artifact_dir / self.stage_id

    def _mineru_config_record(self) -> dict[str, Any] | None:
        """Validate the explicit new-MinerU tools config without modifying it."""

        if self.settings.mineru_config_path is None:
            return None
        config_path = self.settings.mineru_config_path.resolve()
        if not config_path.is_file():
            raise MinerUOutputError("MINERU_CONFIG_NOT_FOUND", f"MinerU tools config does not exist: {config_path}")
        try:
            config = json.loads(config_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise MinerUOutputError("MINERU_CONFIG_INVALID", f"MinerU tools config is not valid JSON: {config_path}") from exc
        if not isinstance(config, dict):
            raise MinerUOutputError("MINERU_CONFIG_INVALID", "MinerU tools config must be a JSON object.")
        if self.settings.mineru_backend == "pipeline":
            models_dir = config.get("models-dir")
            pipeline_dir = models_dir.get("pipeline") if isinstance(models_dir, dict) else None
            if not isinstance(pipeline_dir, str) or not Path(pipeline_dir).is_dir():
                raise MinerUOutputError(
                    "MINERU_PIPELINE_MODELS_NOT_FOUND",
                    "Pipeline backend requires an existing models-dir.pipeline directory in the MinerU tools config.",
                )
        return {"path": str(config_path), "sha256": sha256_file(config_path), "config_version": config.get("config_version")}

    def _invoke_mineru(self, raw_root: Path, page_numbers: tuple[int, ...]) -> tuple[Path, dict[str, Any]]:
        """Invoke the new MinerU CLI on a contiguous, explicitly bounded page range."""

        executable = shutil.which(self.settings.mineru_executable)
        explicit = Path(self.settings.mineru_executable)
        if explicit.is_file():
            executable = str(explicit.resolve())
        if executable is None:
            raise MinerUOutputError(
                "MINERU_EXECUTABLE_NOT_FOUND",
                f"MinerU executable '{self.settings.mineru_executable}' is unavailable. Supply --mineru-output or install MinerU separately.",
            )
        raw_root.mkdir(parents=True, exist_ok=True)
        if page_numbers != tuple(range(page_numbers[0], page_numbers[-1] + 1)):
            raise MinerUOutputError(
                "MINERU_NONCONTIGUOUS_PAGE_SELECTION_UNSUPPORTED",
                "New MinerU CLI accepts one contiguous page range; provide contiguous pages or precomputed output.",
            )
        if self.settings.mineru_method not in {"auto", "txt", "ocr"}:
            raise MinerUOutputError("MINERU_METHOD_INVALID", "MinerU method must be auto, txt, or ocr.")
        config_record = self._mineru_config_record()
        command = [
            executable,
            "-p",
            str(self.settings.pdf_path.resolve()),
            "-o",
            str(raw_root.resolve()),
            "-b",
            self.settings.mineru_backend,
            "-m",
            self.settings.mineru_method,
            "-s",
            str(page_numbers[0] - 1),
            "-e",
            str(page_numbers[-1] - 1),
            *self.settings.extra_mineru_arguments,
        ]
        environment = os.environ.copy()
        if config_record is not None:
            environment["MINERU_TOOLS_CONFIG_JSON"] = config_record["path"]
        try:
            completed = subprocess.run(
                command,
                capture_output=True,
                text=True,
                check=False,
                timeout=600,
                env=environment,
            )
        except subprocess.TimeoutExpired as exc:
            raise MinerUOutputError("MINERU_COMMAND_TIMEOUT", "MinerU exceeded the 10-minute adapter timeout.") from exc
        except OSError as exc:
            raise MinerUOutputError("MINERU_COMMAND_FAILED", f"Could not start MinerU: {exc}") from exc
        (raw_root / "mineru-command.stdout.log").write_text(completed.stdout or "", encoding="utf-8")
        (raw_root / "mineru-command.stderr.log").write_text(completed.stderr or "", encoding="utf-8")
        if completed.returncode != 0:
            diagnostic = (completed.stderr or completed.stdout or "no MinerU output").strip()
            raise MinerUOutputError("MINERU_COMMAND_FAILED", f"MinerU exited with code {completed.returncode}: {diagnostic[:500]}")
        return raw_root, {
            "kind": "MINERU_CLI",
            "executable": executable,
            "backend": self.settings.mineru_backend,
            "method": self.settings.mineru_method,
            "page_range_zero_based": [page_numbers[0] - 1, page_numbers[-1] - 1],
            "tools_config": config_record,
            "command": command,
        }

    def _exception_execution(self, exc: Exception) -> ModuleExecution:
        code = getattr(exc, "code", "DOCUMENT_PARSER_FAILED")
        return ModuleExecution(
            status=ModuleStatus.FAILED,
            data=self.empty_data(),
            issues=[{"code": code, "message": str(exc), "severity": "ERROR", "details": {}}],
        )

    def execute(self, context, inputs: dict[str, dict[str, Any]]) -> ModuleExecution:
        del inputs  # This source stage accepts only its declared settings, never upstream artifacts.
        try:
            pdf_path = self.settings.pdf_path.resolve()
            if not pdf_path.is_file():
                raise MinerUOutputError("INPUT_PDF_NOT_FOUND", f"PDF input does not exist: {pdf_path}")
            selected = tuple(sorted(set(self.settings.page_numbers)))
            if not selected or any(page < 1 for page in selected):
                raise MinerUOutputError("PAGE_SELECTION_REQUIRED", "Pass one or more positive --pages values; full-document mode is intentionally unsupported.")
            source_sha256 = sha256_file(pdf_path)
            artifact_root = self._artifact_root(context)
            layout_path = artifact_root / "document_layout.json"
            render_dir = artifact_root / "rendered_pages"

            if self.settings.raw_output_path is None:
                raw_root, backend = self._invoke_mineru(artifact_root / "raw_mineru", selected)
            else:
                raw_root = self.settings.raw_output_path.resolve()
                backend = {
                    "kind": "MINERU_PRECOMPUTED_OUTPUT",
                    "path": str(raw_root),
                    "tools_config": self._mineru_config_record(),
                }
            raw_outputs = discover_mineru_outputs(raw_root)
            rendered = render_pdf_pages(
                pdf_path=pdf_path,
                page_numbers=selected,
                output_dir=render_dir,
                dpi=self.settings.render_dpi,
                executable=self.settings.pdftoppm_executable,
            )
            data, issues = normalize_mineru_outputs(
                pdf_path=pdf_path,
                source_sha256=source_sha256,
                raw_outputs=raw_outputs,
                raw_root=raw_root,
                page_numbers=selected,
                rendered_pages=rendered,
                layout_json_path=layout_path,
                parse_backend={**backend, "render_dpi": self.settings.render_dpi},
            )
            if self.settings.render_visualization:
                visualizations = render_layout_overlays(data, artifact_root / "visualizations")
                for page in data["pages"]:
                    page["visualization_path"] = str(visualizations[page["page_number"]])
            atomic_write_json(layout_path, data)
            provenance = [
                {
                    "evidence_id": f"source-pdf-{source_sha256[:16]}",
                    "producer": self.stage_id,
                    "source_type": "PDF",
                    "source_ref": str(pdf_path),
                    "source_hash": source_sha256,
                    "page": None,
                    "bbox": None,
                    "field_paths": ["data.source_file", "data.source_sha256", "data.pages"],
                    "notes": "Source PDF hash and selected-page layout provenance.",
                }
            ]
            for raw in data["raw_mineru_outputs"]:
                provenance.append(
                    {
                        "evidence_id": f"mineru-{raw['sha256'][:16]}",
                        "producer": self.stage_id,
                        "source_type": raw["kind"],
                        "source_ref": raw["path"],
                        "source_hash": raw["sha256"],
                        "page": None,
                        "bbox": None,
                        "field_paths": ["data.raw_mineru_outputs", "data.pages"],
                        "notes": "Raw MinerU output retained without semantic interpretation.",
                    }
                )
            tools_config = backend.get("tools_config")
            if isinstance(tools_config, dict):
                provenance.append(
                    {
                        "evidence_id": f"mineru-config-{tools_config['sha256'][:16]}",
                        "producer": self.stage_id,
                        "source_type": "MINERU_TOOLS_CONFIG",
                        "source_ref": tools_config["path"],
                        "source_hash": tools_config["sha256"],
                        "page": None,
                        "bbox": None,
                        "field_paths": ["data.parse_backend"],
                        "notes": "MinerU local model configuration used for this parse or supplied for raw-output replay.",
                    }
                )
            metrics = {
                "selected_page_count": len(data["pages"]),
                "text_block_count": sum(len(page["text_blocks"]) for page in data["pages"]),
                "figure_block_count": sum(len(page["figure_blocks"]) for page in data["pages"]),
                "table_block_count": sum(len(page["table_blocks"]) for page in data["pages"]),
                "caption_count": sum(len(page["captions"]) for page in data["pages"]),
                "unlocated_block_count": sum(len(page["unlocated_blocks"]) for page in data["pages"]),
            }
            status = ModuleStatus.REVIEW_REQUIRED if any(issue["severity"] == "WARNING" for issue in issues) else ModuleStatus.SUCCESS
            return ModuleExecution(status=status, data=data, provenance=provenance, issues=issues, metrics=metrics)
        except (MinerUOutputError, PageRenderError, LayoutVisualizationError) as exc:
            return self._exception_execution(exc)
