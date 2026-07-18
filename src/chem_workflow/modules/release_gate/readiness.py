"""Freeze contracts and report whether the current build is safe to test on paper evidence."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml
from chem_workflow.io import atomic_write_json
from chem_workflow.modules.release_gate.preflight import ReleasePreflight
from chem_workflow.orchestration.schema_audit import FrozenSchemaAuditor
from chem_workflow.schemas.common import SCHEMA_VERSION


READINESS_VERSION = "test-readiness-1.0.0"
REQUIRED_POLICY_RULES = {
    "DUAL_OCSR_VISUAL_RDKIT_AUTO_PASS", "DUAL_OCSR_CONFLICT", "CROP_FAILURE", "STEREO_CONFLICT",
    "UNDEFINED_MARKUSH_OR_DUMMY", "MCS_AMBIGUITY", "METAL_COMPLEX_PARTIAL", "AI_BACKRENDER_INCOMPLETE",
    "SOURCE_EVIDENCE_INSUFFICIENT", "VISUAL_REVIEW_FAILURE", "GRAPH_NOT_READY",
}
REQUIRED_FIXTURES = {
    "clean_single_reaction", "substrate_scope", "multistep_route", "contaminated_crop", "dual_ocsr_conflict",
    "generic_r_group", "open_fragment", "salt_or_ion_pair", "metal_complex", "tetrahedral_stereo",
    "ez_stereo", "axial_stereo", "mcs_ambiguity",
}
CACHE_INVALIDATION_MATRIX = {
    "pdf": ["document_layout", "chemical_semantics", "reaction_topology", "multimodal_mapping", "structure_segments", "crop_qc", "ocsr_candidates", "resolved_structures", "validated_structures", "validated_reactions", "visual_structure_review", "reaction_graph", "aho_csv"],
    "mineru_layout": ["chemical_semantics", "reaction_topology", "multimodal_mapping", "structure_segments", "crop_qc", "ocsr_candidates", "resolved_structures", "validated_structures", "validated_reactions", "visual_structure_review", "reaction_graph", "aho_csv"],
    "selected_crop": ["ocsr_candidates", "resolved_structures", "validated_structures", "validated_reactions", "visual_structure_review", "reaction_graph", "aho_csv"],
    "arbitrated_smiles": ["validated_structures", "validated_reactions", "visual_structure_review", "reaction_graph", "aho_csv"],
    "visual_review": ["reaction_graph", "aho_csv"],
    "conditions": ["reaction_graph", "aho_csv"],
    "csv_format_config": ["aho_csv"],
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
        cache = self._cache_report()
        fixtures = self._fixture_report()
        guard_cases = self._guard_report()
        schema_frozen = schema_audit["schema_version"] == SCHEMA_VERSION and schema_audit["passed"]
        hard_guards_pass = guard_cases["passed"]
        environment_complete = bool(manifest.get("git_commit") and manifest.get("config_sha256") and manifest.get("module_versions") and manifest.get("checkpoint_sha256"))
        blocked = [*preflight["blocking_issues"], *[f"{item['artifact']}:{item.get('code', 'SCHEMA_INCOMPATIBLE')}" for item in schema_records if not item["passed"]]]
        if not environment_complete:
            blocked.append("ENVIRONMENT_MANIFEST_INCOMPLETE:GIT_COMMIT_UNAVAILABLE")
        if not policy["complete"]:
            blocked.append("RELEASE_POLICY_INCOMPLETE")
        if not cache["pass"]:
            blocked.append(str(cache["blocking_issue"]))
        if not fixtures["ready"]:
            blocked.append("GOLDEN_FIXTURES_PLACEHOLDER_OR_INCOMPLETE")
        if not self.artifacts:
            blocked.append("PIPELINE_INCOMPLETE:NO_REAL_ARTIFACT_SET")
        if not hard_guards_pass:
            blocked.append("PIPELINE_INCOMPLETE:HARD_FAILURE_GUARD_TEST_FAILED")
        ready = bool(schema_frozen and preflight["preflight_pass"] and policy["complete"] and cache["pass"] and hard_guards_pass and fixtures["ready"] and not blocked)
        report = {
            "readiness_version": READINESS_VERSION, "schema_frozen": schema_frozen, "preflight_pass": preflight["preflight_pass"], "environment_manifest_complete": environment_complete, "release_policy_complete": policy["complete"], "cache_invalidation_pass": cache["pass"], "hard_failure_guards_pass": hard_guards_pass, "golden_fixture_ready": fixtures["ready"], "ready_for_real_test": ready,
            "schema_records": schema_records, "schema_audit": schema_audit, "preflight_report": preflight, "release_policy": policy, "cache_invalidation": cache, "hard_failure_guard_tests": guard_cases, "golden_fixtures": fixtures, "blocking_issues": sorted(set(blocked)), "warnings": ["No chemistry extraction, OCSR, OCR, RDKit inference, or full-paper run was performed by the release gate."], "created_at": datetime.now(UTC).isoformat(),
        }
        return {"report": report, "manifest": manifest, "cache": cache}

    def _policy(self, config: dict[str, Any]) -> dict[str, Any]:
        policy = _yaml(self.root / str(config["policy_path"]))
        rules = {item.get("id") for item in policy.get("rules", []) if isinstance(item, dict)}
        immutable = policy.get("immutable_rules", {})
        complete = REQUIRED_POLICY_RULES <= rules and immutable.get("ai_may_modify_release_flags") is False and immutable.get("ai_may_generate_smiles") is False and immutable.get("graph_must_be_ready_for_csv") is True and immutable.get("mock_or_fixture_fallback_allowed") is False
        return {"path": str(self.root / str(config["policy_path"])), "policy_id": policy.get("policy_id"), "policy_version": policy.get("policy_version"), "rule_ids": sorted(item for item in rules if isinstance(item, str)), "missing_rules": sorted(REQUIRED_POLICY_RULES - rules), "complete": complete}

    @staticmethod
    def _cache_report() -> dict[str, Any]:
        expected = {
            "pdf": {"aho_csv", "reaction_graph", "document_layout"}, "mineru_layout": {"chemical_semantics", "reaction_topology", "aho_csv"},
            "selected_crop": {"ocsr_candidates", "validated_structures", "aho_csv"}, "arbitrated_smiles": {"validated_structures", "visual_structure_review", "aho_csv"},
            "visual_review": {"reaction_graph", "aho_csv"}, "conditions": {"reaction_graph", "aho_csv"}, "csv_format_config": {"aho_csv"},
        }
        checks = [{"input_change": key, "expected_downstream": sorted(value), "declared_downstream": CACHE_INVALIDATION_MATRIX.get(key, []), "passed": value <= set(CACHE_INVALIDATION_MATRIX.get(key, []))} for key, value in expected.items()]
        matrix_pass = all(item["passed"] for item in checks)
        # Individual OCSR/RDKit/graph/export checkpoints are fingerprinted, but
        # a single coordinator has not yet been wired into every early stage.
        # Do not call this production-ready until that enforcement exists.
        return {"matrix_version": "1.0.0", "checks": checks, "matrix_pass": matrix_pass, "enforcement_pass": False, "pass": False, "blocking_issue": "GLOBAL_CACHE_INVALIDATION_ENFORCEMENT_NOT_WIRED", "note": "The declared invalidation closure is tested, but global invalidation is not yet centrally enforced across every stage; stale reuse therefore remains a release blocker."}

    def _fixture_report(self) -> dict[str, Any]:
        root = self.root / "fixtures" / "golden"
        rows = []
        for name in sorted(REQUIRED_FIXTURES):
            expected = root / name / "expected.yaml"
            valid = False
            if expected.is_file():
                try:
                    data = _yaml(expected)
                    valid = not bool(data.get("placeholder")) and all(key in data for key in ("fixture_id", "input_evidence", "expected_structure_boxes", "expected_reaction", "expected_smiles_or_status", "expected_stereo_status", "expected_conditions", "expected_module_statuses", "release_decision"))
                except Exception:
                    valid = False
            rows.append({"fixture": name, "path": str(expected), "passed": valid})
        return {"root": str(root), "fixtures": rows, "ready": all(item["passed"] for item in rows), "reference_format": str(root / "fixture_format.yaml")}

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
