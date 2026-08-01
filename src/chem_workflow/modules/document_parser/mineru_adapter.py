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
from chem_workflow.subprocess_utils import UTF8_ENCODING, utf8_subprocess_env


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

    @staticmethod
    def _stage_mineru_input(pdf_path: Path, source_sha256: str, artifact_root: Path) -> dict[str, str]:
        """Give MinerU a short, deterministic file name without changing the source PDF.

        New MinerU versions derive an internal output directory from the input file
        stem.  Long publication titles can exceed Windows path limits once MinerU
        adds its task, mode, and image-asset subdirectories.  A content-addressed
        hardlink avoids that failure while keeping the original source path and
        hash as the document provenance.  Copying is a cross-volume fallback only.
        """

        stage_dir = artifact_root / "mineru_input"
        stage_dir.mkdir(parents=True, exist_ok=True)
        staged_path = stage_dir / f"source-{source_sha256[:16]}.pdf"
        if staged_path.exists():
            if not staged_path.is_file() or sha256_file(staged_path) != source_sha256:
                raise MinerUOutputError(
                    "MINERU_INPUT_STAGE_HASH_MISMATCH",
                    f"Existing staged input is not the declared source PDF: {staged_path}",
                )
            materialization = "REUSED"
        else:
            try:
                os.link(pdf_path, staged_path)
                materialization = "HARDLINK"
            except OSError:
                try:
                    shutil.copy2(pdf_path, staged_path)
                    materialization = "COPY"
                except OSError as exc:
                    raise MinerUOutputError(
                        "MINERU_INPUT_STAGE_FAILED",
                        f"Could not materialize a short-path MinerU input: {staged_path}",
                    ) from exc
            if sha256_file(staged_path) != source_sha256:
                raise MinerUOutputError(
                    "MINERU_INPUT_STAGE_HASH_MISMATCH",
                    f"Staged input hash differs from source PDF: {staged_path}",
                )
        return {
            "source_path": str(pdf_path),
            "source_sha256": source_sha256,
            "staged_path": str(staged_path),
            "staged_sha256": source_sha256,
            "materialization": materialization,
            "reason": "WINDOWS_MINERU_SHORT_PATH",
        }

    def _invoke_mineru(
        self,
        raw_root: Path,
        page_numbers: tuple[int, ...],
        mineru_input_path: Path,
    ) -> tuple[Path, dict[str, Any]]:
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
            str(mineru_input_path.resolve()),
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
        environment = utf8_subprocess_env()
        if config_record is not None:
            environment["MINERU_TOOLS_CONFIG_JSON"] = config_record["path"]
        stdout_log = raw_root / "mineru-command.stdout.log"
        stderr_log = raw_root / "mineru-command.stderr.log"
        try:
            # MinerU's CLI owns a temporary FastAPI child process.  Capturing its
            # stdout/stderr through pipes can make ``communicate`` wait for that
            # child to close inherited handles even after the CLI parent has
            # completed the parse.  File logs retain diagnostics without turning
            # process cleanup latency into a false parser timeout.
            with stdout_log.open("w", encoding="utf-8", errors="replace") as stdout, stderr_log.open(
                "w", encoding="utf-8", errors="replace"
            ) as stderr:
                process = subprocess.Popen(
                    command,
                    stdout=stdout,
                    stderr=stderr,
                    text=True,
                    encoding=UTF8_ENCODING,
                    errors="strict",
                    env=environment,
                )
                try:
                    return_code = process.wait(timeout=600)
                except subprocess.TimeoutExpired as exc:
                    process.kill()
                    process.wait()
                    raise MinerUOutputError("MINERU_COMMAND_TIMEOUT", "MinerU exceeded the 10-minute adapter timeout.") from exc
        except OSError as exc:
            raise MinerUOutputError("MINERU_COMMAND_FAILED", f"Could not start MinerU: {exc}") from exc
        diagnostic = "\n".join(
            part
            for part in (
                stdout_log.read_text(encoding="utf-8", errors="replace").strip(),
                stderr_log.read_text(encoding="utf-8", errors="replace").strip(),
            )
            if part
        )
        exit_policy = "ZERO_EXIT"
        if return_code != 0:
            try:
                discover_mineru_outputs(raw_root)
                complete_outputs_present = True
            except MinerUOutputError:
                complete_outputs_present = False
            managed_service_shutdown = "Managed MinerU process" in diagnostic
            if not (complete_outputs_present and managed_service_shutdown):
                raise MinerUOutputError("MINERU_COMMAND_FAILED", f"MinerU exited with code {return_code}: {(diagnostic or 'no MinerU output')[:500]}")
            exit_policy = "COMPLETE_OUTPUT_AFTER_SERVICE_SHUTDOWN_FAILURE"
        return raw_root, {
            "kind": "MINERU_CLI",
            "executable": executable,
            "backend": self.settings.mineru_backend,
            "method": self.settings.mineru_method,
            "page_range_zero_based": [page_numbers[0] - 1, page_numbers[-1] - 1],
            "tools_config": config_record,
            "command": command,
            "cli_returncode": return_code,
            "cli_exit_policy": exit_policy,
            "cli_diagnostic_log_paths": {"stdout": str(stdout_log), "stderr": str(stderr_log)},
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

            input_staging = self._stage_mineru_input(pdf_path, source_sha256, artifact_root)
            staged_input_path = Path(input_staging["staged_path"])
            if self.settings.raw_output_path is None:
                raw_root, backend = self._invoke_mineru(
                    artifact_root / "raw_mineru",
                    selected,
                    staged_input_path,
                )
                backend["input_staging"] = input_staging
            else:
                raw_root = self.settings.raw_output_path.resolve()
                backend = {
                    "kind": "MINERU_PRECOMPUTED_OUTPUT",
                    "path": str(raw_root),
                    "backend": self.settings.mineru_backend,
                    "method": self.settings.mineru_method,
                    "tools_config": self._mineru_config_record(),
                    "input_staging": input_staging,
                }
            raw_outputs = discover_mineru_outputs(raw_root)
            rendered = render_pdf_pages(
                pdf_path=staged_input_path,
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
            if backend.get("cli_exit_policy") == "COMPLETE_OUTPUT_AFTER_SERVICE_SHUTDOWN_FAILURE":
                issues.append(
                    {
                        "code": "MINERU_SERVICE_SHUTDOWN_FAILED_AFTER_COMPLETE_OUTPUT",
                        "message": "MinerU wrote complete raw outputs but reported a managed FastAPI service shutdown failure.",
                        "severity": "WARNING",
                        "details": {
                            "returncode": backend.get("cli_returncode"),
                            "logs": backend.get("cli_diagnostic_log_paths"),
                        },
                    }
                )
            if self.settings.render_visualization:
                visualizations = render_layout_overlays(data, artifact_root / "visualizations")
                for page in data["pages"]:
                    page["visualization_path"] = str(visualizations[page["page_number"]])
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
                        "notes": (
                            "Raw MinerU output retained without semantic interpretation; "
                            f"format={raw['format_version']}, mineru_version={raw['mineru_version']}, "
                            f"parse_mode={raw['parse_mode']}."
                        ),
                    }
                )
            unmapped_path = data.get("normalizer_unmapped_blocks_path")
            unmapped_sha256 = data.get("normalizer_unmapped_blocks_sha256")
            if isinstance(unmapped_path, str) and isinstance(unmapped_sha256, str):
                provenance.append(
                    {
                        "evidence_id": f"normalizer-unmapped-{unmapped_sha256[:16]}",
                        "producer": self.stage_id,
                        "source_type": "MINERU_NORMALIZER_UNMAPPED_BLOCKS",
                        "source_ref": unmapped_path,
                        "source_hash": unmapped_sha256,
                        "page": None,
                        "bbox": None,
                        "field_paths": ["data.normalizer_unmapped_blocks_path", "data.normalization"],
                        "notes": "Unmapped raw MinerU fields or blocks retained for compatibility audit; never used as chemistry input.",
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
            input_staging = backend.get("input_staging")
            if isinstance(input_staging, dict):
                provenance.append(
                    {
                        "evidence_id": f"mineru-staged-input-{source_sha256[:16]}",
                        "producer": self.stage_id,
                        "source_type": "MINERU_INPUT_STAGE",
                        "source_ref": input_staging["staged_path"],
                        "source_hash": input_staging["staged_sha256"],
                        "page": None,
                        "bbox": None,
                        "field_paths": ["data.parse_backend"],
                        "notes": (
                            "Short-path MinerU input materialized from the declared source PDF "
                            f"using {input_staging['materialization']}; source provenance remains data.source_file."
                        ),
                    }
                )
            metrics = {
                "selected_page_count": len(data["pages"]),
                "text_block_count": sum(len(page["text_blocks"]) for page in data["pages"]),
                "figure_block_count": sum(len(page["figure_blocks"]) for page in data["pages"]),
                "table_block_count": sum(len(page["table_blocks"]) for page in data["pages"]),
                "caption_count": sum(len(page["captions"]) for page in data["pages"]),
                "unlocated_block_count": sum(len(page["unlocated_blocks"]) for page in data["pages"]),
                "raw_valid_text_block_count": data["normalization"]["raw_valid_counts"]["text"],
                "raw_valid_image_block_count": data["normalization"]["raw_valid_counts"]["image"],
                "normalizer_unmapped_block_count": data["normalization"]["unmapped_block_count"],
                "false_release_count": 0,
            }
            if any(issue["severity"] == "ERROR" for issue in issues):
                status = ModuleStatus.FAILED
            elif any(issue["severity"] == "WARNING" for issue in issues):
                status = ModuleStatus.REVIEW_REQUIRED
            else:
                status = ModuleStatus.SUCCESS
            return ModuleExecution(status=status, data=data, provenance=provenance, issues=issues, metrics=metrics)
        except (MinerUOutputError, PageRenderError, LayoutVisualizationError) as exc:
            return self._exception_execution(exc)
