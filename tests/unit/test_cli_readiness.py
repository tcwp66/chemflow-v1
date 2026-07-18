from __future__ import annotations

import argparse
import json

import chem_workflow.cli as cli


def test_test_readiness_cli_distinguishes_smoke_from_full_paper_readiness(tmp_path, monkeypatch, capsys) -> None:
    class _FakeReadinessRunner:
        def __init__(self, *args, **kwargs) -> None:
            del args, kwargs

        def write(self, destination):
            del destination
            return {
                "report": {
                    "preflight_pass": True,
                    "minimum_golden_fixtures_ready": True,
                    "ready_for_single_reaction_smoke_test": True,
                    "ready_for_full_paper_test": False,
                    "ready_for_real_test": False,
                    "blocking_issues": ["GOLDEN_FIXTURES_PLACEHOLDER_OR_INCOMPLETE"],
                }
            }

    monkeypatch.setattr(cli, "ReleaseReadinessRunner", _FakeReadinessRunner)
    exit_code = cli.command_test_readiness(
        argparse.Namespace(
            run_id="readiness-cli-test",
            output_root=tmp_path,
            config=tmp_path / "release_gate.yaml",
            input=tmp_path / "paper.pdf",
            artifact=[],
        )
    )
    payload = json.loads(capsys.readouterr().out)
    assert exit_code == 1
    assert payload["preflight_pass"] is True
    assert payload["minimum_golden_fixtures_ready"] is True
    assert payload["ready_for_single_reaction_smoke_test"] is True
    assert payload["ready_for_full_paper_test"] is False
