from __future__ import annotations

import json
import sys
from pathlib import Path

from chem_workflow.modules.visual_reviewer.adapters import JsonCommandVisualReviewer


def test_json_visual_reviewer_rejects_any_smiles_or_release_field(tmp_path) -> None:
    worker = tmp_path / "bad_reviewer.py"
    worker.write_text(
        "import json, sys\n"
        "json.loads(sys.stdin.read())\n"
        "print(json.dumps({'status': 'SUCCESS', 'review': {'outcome': 'PASS', 'new_smiles': 'CCO'}}))\n",
        encoding="utf-8",
    )
    result = JsonCommandVisualReviewer((sys.executable, str(worker))).review({"review_id": "blind"})
    assert result.status == "SCOPE_VIOLATION"
    assert result.review is None


def test_json_visual_reviewer_receives_blinded_bundle_and_returns_only_checks(tmp_path) -> None:
    worker = tmp_path / "reviewer.py"
    worker.write_text(
        "import json, sys\n"
        "request = json.loads(sys.stdin.read())\n"
        "assert request['bundle']['arbitration_summary']['ocrs_model_origin_visible'] is False\n"
        "print(json.dumps({'status': 'SUCCESS', 'review': {'outcome': 'PASS', 'scaffold_match': True, 'atom_elements_match': True, 'substituent_identity_match': True, 'substituent_position_match': True, 'bond_order_match': True, 'charge_match': True, 'component_count_match': True, 'abbreviation_match': True, 'stereo_match': None, 'missing_in_render': [], 'extra_in_render': [], 'unexplained_differences': [], 'confidence': 0.9, 'reviewer_model': 'test', 'prompt_version': 'visual-review-v1-blinded'}}))\n",
        encoding="utf-8",
    )
    result = JsonCommandVisualReviewer((sys.executable, str(worker))).review(
        {"review_id": "blind", "arbitration_summary": {"ocrs_model_origin_visible": False}}
    )
    assert result.status == "SUCCESS"
    assert result.review and result.review["outcome"] == "PASS"
