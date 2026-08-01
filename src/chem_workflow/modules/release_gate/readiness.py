"""Freeze contracts and report whether the current build is safe to test on paper evidence."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml
from chem_workflow.io import atomic_write_json, sha256_file
from chem_workflow.modules.release_gate.preflight import ReleasePreflight
from chem_workflow.orchestration.cache_coordinator import CacheCoordinator
from chem_workflow.orchestration.schema_audit import FrozenSchemaAuditor
from chem_workflow.schemas.common import SCHEMA_VERSION


READINESS_VERSION = "test-readiness-1.3.0"
REQUIRED_POLICY_RULES = {
    "DUAL_OCSR_VISUAL_RDKIT_AUTO_PASS", "DUAL_OCSR_CONFLICT", "CROP_FAILURE", "STEREO_CONFLICT",
    "UNDEFINED_MARKUSH_OR_DUMMY", "MCS_AMBIGUITY", "METAL_COMPLEX_PARTIAL", "AI_BACKRENDER_INCOMPLETE",
    "SOURCE_EVIDENCE_INSUFFICIENT", "VISUAL_REVIEW_FAILURE", "GRAPH_NOT_READY", "STEREO_EVIDENCE_GATE",
    "AI_VISION_CANDIDATE_RECOVERY", "AI_VISION_CANDIDATE_REJECTION",
}
REQUIRED_FIXTURES = {
    "clean_single_reaction", "substrate_scope", "multistep_route", "contaminated_crop", "dual_ocsr_conflict",
    "generic_r_group", "open_fragment", "salt_or_ion_pair", "metal_complex", "tetrahedral_stereo",
    "ez_stereo", "axial_stereo", "mcs_ambiguity",
}
MINIMUM_GOLDEN_FIXTURES = {
    "clean_single_reaction",
    "contaminated_crop",
    "dual_ocsr_conflict",
    "tetrahedral_stereo",
    "generic_r_group",
}
_FIXTURE_REQUIRED_FIELDS = {
    "fixture_id",
    "placeholder",
    "curation_status",
    "scope",
    "input_evidence",
    "expected_structure_boxes",
    "expected_reaction",
    "expected_smiles_or_status",
    "expected_stereo_status",
    "expected_conditions",
    "expected_module_statuses",
    "release_decision",
    "expected_review_route",
    "evidence_refs",
}
_RELEASE_DECISIONS = {
    "AUTO_RELEASE",
    "AI_REVIEW_REQUIRED",
    "AI_REVIEW_THEN_RECROP_QC",
    "STEREO_REVIEW_REQUIRED",
    "HUMAN_REVIEW_REQUIRED",
    "BLOCKED_FROM_RELEASE",
    "CONTROLLED_REVIEW_REQUIRED",
    "REVIEW_QUEUE",
}
CACHE_INVALIDATION_MATRIX = {
    "pdf": ["document_parser", "semantic_parser", "topology_parser", "multimodal_mapper", "structure_segmenter", "crop_qc", "ocsr", "structure_resolver", "validator", "visual_structure_reviewer", "stereo_evidence", "reaction_graph", "exporter"],
    "mineru_layout": ["semantic_parser", "topology_parser", "multimodal_mapper", "structure_segmenter", "crop_qc", "ocsr", "structure_resolver", "validator", "visual_structure_reviewer", "stereo_evidence", "reaction_graph", "exporter"],
    "selected_crop": ["ocsr", "structure_resolver", "validator", "visual_structure_reviewer", "stereo_evidence", "reaction_graph", "exporter"],
    "arbitrated_smiles": ["validator", "visual_structure_reviewer", "stereo_evidence", "reaction_graph", "exporter"],
    "visual_review": ["stereo_evidence", "reaction_graph", "exporter"],
    "si_text_or_layout": ["stereo_evidence", "reaction_graph", "exporter"],
    "stereo_evidence": ["reaction_graph", "exporter"],
    "conditions": ["reaction_graph", "exporter"],
    "csv_format_config": ["exporter"],
}
def _yaml(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        value = yaml.safe_load(handle) or {}
    if not isinstance(value, dict):
        raise ValueError(f"YAML root must be an object: {path}")
    return value


def evaluate_hard_failures(metrics: dict[str, Any], *, execution_mode: str) -> list[str]:
    """No value is inferred: absent/zero required work is always an explicit failure."""
    checks = {
        "MINERU_PAGE_COUNT_ZERO": metrics.get("mineru_page_count", 0) > 0,
        "REACTION_CANDIDATES_ZERO": not (metrics.get("reaction_evidence_expected") is True and metrics.get("semantic_candidates", 0) == 0 and metrics.get("topology_candidates", 0) == 0),
        "DECIMER_STRUCTURE_COUNT_ZERO": metrics.get("decimer_structure_count", 0) > 0,
        "ALL_CROPS_GATE_REJECTED": metrics.get("release_to_ocsr_count", 0) > 0,
        "OCSR_CALL_COUNT_ZERO": metrics.get("ocsr_invocation_count", 0) > 0,
        "RDKIT_VALIDATION_COUNT_ZERO": metrics.get("rdkit_validation_count", 0) > 0,
        "VISUAL_REVIEW_CALL_COUNT_ZERO": not (metrics.get("visual_review_required") is True and metrics.get("visual_review_invocation_count", 0) == 0),
        "REACTION_GRAPH_EMPTY": metrics.get("reaction_graph_count", 0) > 0,
        "READY_FOR_EXPORT_ZERO": metrics.get("ready_for_export_count", 0) > 0,
        "CSV_HEADER_ONLY": metrics.get("csv_row_count", 0) > 0,
        "MOCK_OR_FIXTURE_FALLBACK": execution_mode == "real",
        "STALE_CHECKPOINT_REUSED": metrics.get("stale_checkpoint_reused") is not True,
    }
    return [name for name, passed in checks.items() if not passed]


class ReleaseReadinessRunner:
    def __init__(self, config_path: Path, input_path: Path, output_root: Path, artifacts: dict[str, Path] | None = None) -> None:
        self.config_path = config_path.resolve()
        self.input_path = input_path.resolve()
        self.output_root = output_root.resolve()
        self.artifacts = {name: path.resolve() for name, path in (artifacts or {}).items()}
        self.root = Path(__file__).resolve().parents[4]

    def run(self) -> dict[str, Any]:
        config = _yaml(self.config_path).get("release_gate", {})
        if not isinstance(config, dict):
            raise ValueError("release_gate config is required")
        preflight, manifest = ReleasePreflight(self.config_path, self.input_path, self.output_root).run()
        auditor = FrozenSchemaAuditor(self.root / str(config["schema_freeze_path"]))
        schema_audit = auditor.audit(self.artifacts)
        schema_records = schema_audit["records"]
        policy = self._policy(config)
        cache = self._cache_report(config)
        fixtures = self._fixture_report()
        guard_cases = self._guard_report()
        schema_contract_available = schema_audit["schema_version"] == SCHEMA_VERSION
        schema_frozen = schema_contract_available and schema_audit["passed"]
        hard_guards_pass = guard_cases["passed"]
        environment_complete = bool(manifest.get("git_commit") and manifest.get("config_sha256") and manifest.get("module_versions") and manifest.get("checkpoint_sha256"))
        blocked = [*preflight["blocking_issues"], *[f"{item['artifact']}:{item.get('code', 'SCHEMA_INCOMPATIBLE')}" for item in schema_records if not item["passed"]]]
        if not environment_complete:
            blocked.append("ENVIRONMENT_MANIFEST_INCOMPLETE:GIT_COMMIT_UNAVAILABLE")
        if not policy["complete"]:
            blocked.append("RELEASE_POLICY_INCOMPLETE")
        if not cache["pass"]:
            blocked.append(str(cache["blocking_issue"]))
        if not fixtures["full_ready"]:
            blocked.append("GOLDEN_FIXTURES_PLACEHOLDER_OR_INCOMPLETE")
        if not self.artifacts:
            blocked.append("PIPELINE_INCOMPLETE:NO_REAL_ARTIFACT_SET")
        if not hard_guards_pass:
            blocked.append("PIPELINE_INCOMPLETE:HARD_FAILURE_GUARD_TEST_FAILED")
        ready_for_single_reaction_smoke_test = bool(
            schema_contract_available
            and preflight["preflight_pass"]
            and policy["complete"]
            and cache["pass"]
            and hard_guards_pass
            and fixtures["minimum_ready"]
        )
        ready = bool(schema_frozen and preflight["preflight_pass"] and policy["complete"] and cache["pass"] and hard_guards_pass and fixtures["full_ready"] and not blocked)
        report = {
            "readiness_version": READINESS_VERSION, "schema_frozen": schema_frozen, "schema_contract_available": schema_contract_available, "preflight_pass": preflight["preflight_pass"], "environment_manifest_complete": environment_complete, "release_policy_complete": policy["complete"], "cache_invalidation_pass": cache["pass"], "hard_failure_guards_pass": hard_guards_pass, "golden_fixture_ready": fixtures["full_ready"], "minimum_golden_fixtures_ready": fixtures["minimum_ready"], "ready_for_single_reaction_smoke_test": ready_for_single_reaction_smoke_test, "ready_for_full_paper_test": ready, "ready_for_real_test": ready,
            "schema_records": schema_records, "schema_audit": schema_audit, "preflight_report": preflight, "release_policy": policy, "cache_invalidation": cache, "hard_failure_guard_tests": guard_cases, "golden_fixtures": fixtures, "blocking_issues": sorted(set(blocked)), "warnings": ["No chemistry extraction, OCSR, OCR, RDKit inference, or full-paper run was performed by the release gate."], "created_at": datetime.now(UTC).isoformat(),
        }
        return {"report": report, "manifest": manifest, "cache": cache}

    def _policy(self, config: dict[str, Any]) -> dict[str, Any]:
        policy = _yaml(self.root / str(config["policy_path"]))
        rules = {item.get("id") for item in policy.get("rules", []) if isinstance(item, dict)}
        immutable = policy.get("immutable_rules", {})
        stereo = policy.get("stereochemistry", {}) if isinstance(policy.get("stereochemistry"), dict) else {}
        complete = (
            REQUIRED_POLICY_RULES <= rules
            and immutable.get("ai_may_modify_release_flags") is False
            # A proposal is allowed only through the narrowly-defined
            # source-hash-bound recovery route.  AI still may not alter
            # release flags, and the file-review protocol remains unable to
            # generate SMILES so that its later visual check is independent.
            and immutable.get("ai_may_generate_smiles") is True
            and immutable.get("file_review_may_modify_release_flags") is False
            and immutable.get("file_review_may_generate_smiles") is False
            and immutable.get("graph_must_be_ready_for_csv") is True
            and immutable.get("mock_or_fixture_fallback_allowed") is False
            and stereo.get("mode") in {"strict_stereo", "connectivity_allowed"}
            and stereo.get("release_to_csv_requires_stereo") is True
        )
        return {"path": str(self.root / str(config["policy_path"])), "policy_id": policy.get("policy_id"), "policy_version": policy.get("policy_version"), "rule_ids": sorted(item for item in rules if isinstance(item, str)), "missing_rules": sorted(REQUIRED_POLICY_RULES - rules), "complete": complete}

    def _cache_report(self, config: dict[str, Any]) -> dict[str, Any]:
        configured = config.get("cache_policy_path", "config/cache_policy.yaml")
        path = (self.root / str(configured)).resolve()
        return CacheCoordinator(config={}, project_root=self.root, policy_path=path).verification_report()

    def _fixture_report(self) -> dict[str, Any]:
        root = self.root / "fixtures" / "golden"
        rows = []
        for name in sorted(REQUIRED_FIXTURES):
            expected = root / name / "expected.yaml"
            valid, reasons = self._validate_fixture(name, expected)
            rows.append({"fixture": name, "path": str(expected), "passed": valid, "reasons": reasons, "minimum_required": name in MINIMUM_GOLDEN_FIXTURES})
        minimum_ready = all(item["passed"] for item in rows if item["fixture"] in MINIMUM_GOLDEN_FIXTURES)
        full_ready = all(item["passed"] for item in rows)
        return {
            "root": str(root),
            "fixtures": rows,
            "minimum_required_fixtures": sorted(MINIMUM_GOLDEN_FIXTURES),
            "minimum_ready": minimum_ready,
            "full_ready": full_ready,
            "ready": full_ready,
            "reference_format": str(root / "fixture_format.yaml"),
        }

    @staticmethod
    def _validate_fixture(name: str, expected: Path) -> tuple[bool, list[str]]:
        """Validate evidence-backed fixture metadata without executing chemistry."""

        if not expected.is_file():
            return False, ["EXPECTED_FILE_MISSING"]
        try:
            data = _yaml(expected)
        except Exception:
            return False, ["EXPECTED_YAML_INVALID"]
        missing = sorted(_FIXTURE_REQUIRED_FIELDS - set(data))
        if missing:
            return False, [f"MISSING_FIELDS:{','.join(missing)}"]
        reasons: list[str] = []
        if data.get("fixture_id") != name:
            reasons.append("FIXTURE_ID_MISMATCH")
        if data.get("placeholder") is not False:
            reasons.append("FIXTURE_PLACEHOLDER")
        if data.get("curation_status") not in {"MANUALLY_ADJUDICATED", "SYNTHETIC_REGRESSION_REFERENCE"}:
            reasons.append("CURATION_STATUS_INVALID")
        if data.get("scope") not in {"unit", "single_reaction_smoke", "real_paper_benchmark"}:
            reasons.append("FIXTURE_SCOPE_INVALID")

        evidence = data.get("input_evidence")
        if not isinstance(evidence, dict):
            reasons.append("INPUT_EVIDENCE_INVALID")
        else:
            files = evidence.get("source_files")
            hashes = evidence.get("sha256")
            pages = evidence.get("pages")
            if not isinstance(files, list) or not files or not isinstance(hashes, list) or len(files) != len(hashes):
                reasons.append("INPUT_EVIDENCE_MANIFEST_INVALID")
            else:
                for source_file, digest in zip(files, hashes):
                    if not isinstance(source_file, str) or not isinstance(digest, str) or len(digest) != 64:
                        reasons.append("INPUT_EVIDENCE_HASH_INVALID")
                        continue
                    source = (expected.parent / source_file).resolve()
                    if expected.parent.resolve() not in source.parents or not source.is_file():
                        reasons.append("INPUT_EVIDENCE_FILE_MISSING")
                    elif sha256_file(source) != digest.casefold():
                        reasons.append("INPUT_EVIDENCE_HASH_MISMATCH")
            if not isinstance(pages, list) or not pages or not all(isinstance(page, int) and page >= 1 for page in pages):
                reasons.append("INPUT_EVIDENCE_PAGES_INVALID")

        boxes = data.get("expected_structure_boxes")
        if not isinstance(boxes, list) or not boxes:
            reasons.append("STRUCTURE_BOXES_INVALID")
        else:
            for box in boxes:
                if not isinstance(box, dict) or not all(isinstance(box.get(key), str) and box[key] for key in ("object_id", "figure_id", "reaction_role")) or not isinstance(box.get("page"), int) or not isinstance(box.get("bbox"), list) or len(box["bbox"]) != 4 or not all(isinstance(value, (int, float)) for value in box["bbox"]):
                    reasons.append("STRUCTURE_BOX_INVALID")
                    break

        reaction = data.get("expected_reaction")
        if not isinstance(reaction, dict) or not isinstance(reaction.get("reaction_id"), str) or not isinstance(reaction.get("reactant_object_ids"), list) or not isinstance(reaction.get("product_object_ids"), list) or not isinstance(reaction.get("evidence_refs"), list) or not reaction["evidence_refs"]:
            reasons.append("REACTION_EXPECTATION_INVALID")

        smiles_rows = data.get("expected_smiles_or_status")
        if not isinstance(smiles_rows, list) or not smiles_rows:
            reasons.append("SMILES_EXPECTATION_INVALID")
        else:
            for row in smiles_rows:
                if not isinstance(row, dict) or not isinstance(row.get("structure_id"), str) or not isinstance(row.get("status"), str) or "smiles" not in row or (row["smiles"] is not None and not isinstance(row["smiles"], str)) or not isinstance(row.get("evidence_refs"), list) or not row["evidence_refs"]:
                    reasons.append("SMILES_EXPECTATION_ROW_INVALID")
                    break
                if row["status"] in {"NO_DEFINITE_STRUCTURE", "OCSR_WITHHELD_BY_CROP_GATE", "DUAL_OCSR_CONFLICT"} and row["smiles"] is not None:
                    reasons.append("WITHHELD_SMILES_MUST_BE_NULL")
                    break

        stereo_rows = data.get("expected_stereo_status")
        if not isinstance(stereo_rows, list) or not stereo_rows or not all(isinstance(row, dict) and isinstance(row.get("structure_id"), str) and isinstance(row.get("status"), str) and isinstance(row.get("evidence_refs"), list) and row["evidence_refs"] for row in stereo_rows):
            reasons.append("STEREO_EXPECTATION_INVALID")
        if not isinstance(data.get("expected_conditions"), dict) or not data["expected_conditions"]:
            reasons.append("CONDITIONS_EXPECTATION_INVALID")
        if not isinstance(data.get("expected_module_statuses"), dict) or not data["expected_module_statuses"] or not all(isinstance(value, str) and value for value in data["expected_module_statuses"].values()):
            reasons.append("MODULE_STATUS_EXPECTATION_INVALID")
        if data.get("release_decision") not in _RELEASE_DECISIONS:
            reasons.append("RELEASE_DECISION_INVALID")
        if not isinstance(data.get("expected_review_route"), str) or not data["expected_review_route"]:
            reasons.append("REVIEW_ROUTE_INVALID")
        if not isinstance(data.get("evidence_refs"), list) or not data["evidence_refs"] or not all(isinstance(ref, str) and ref for ref in data["evidence_refs"]):
            reasons.append("EVIDENCE_REFS_INVALID")
        return not reasons, sorted(set(reasons))

    @staticmethod
    def _guard_report() -> dict[str, Any]:
        bad = evaluate_hard_failures({"reaction_evidence_expected": True, "visual_review_required": True}, execution_mode="mock")
        good = evaluate_hard_failures({"mineru_page_count": 1, "reaction_evidence_expected": True, "semantic_candidates": 1, "topology_candidates": 1, "decimer_structure_count": 1, "release_to_ocsr_count": 1, "ocsr_invocation_count": 2, "rdkit_validation_count": 1, "visual_review_required": True, "visual_review_invocation_count": 1, "reaction_graph_count": 1, "ready_for_export_count": 1, "csv_row_count": 1, "stale_checkpoint_reused": False}, execution_mode="real")
        required_bad = {"MINERU_PAGE_COUNT_ZERO", "REACTION_CANDIDATES_ZERO", "DECIMER_STRUCTURE_COUNT_ZERO", "ALL_CROPS_GATE_REJECTED", "OCSR_CALL_COUNT_ZERO", "RDKIT_VALIDATION_COUNT_ZERO", "VISUAL_REVIEW_CALL_COUNT_ZERO", "REACTION_GRAPH_EMPTY", "READY_FOR_EXPORT_ZERO", "CSV_HEADER_ONLY", "MOCK_OR_FIXTURE_FALLBACK"}
        return {"passed": required_bad <= set(bad) and not good, "failing_fixture_codes": bad, "passing_fixture_codes": good}

    def write(self, destination: Path) -> dict[str, Any]:
        result = self.run()
        destination.mkdir(parents=True, exist_ok=True)
        atomic_write_json(destination / "test_readiness_report.json", result["report"])
        atomic_write_json(destination / "environment_manifest.json", result["manifest"])
        atomic_write_json(destination / "cache_invalidation_report.json", result["cache"])
        return result
