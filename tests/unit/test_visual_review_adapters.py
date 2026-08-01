from __future__ import annotations

import json
import sys
from pathlib import Path

from chem_workflow.modules.visual_reviewer.adapters import JsonCommandVisualReviewer
from chem_workflow.modules.visual_reviewer.topology_validator import TOPOLOGY_REVIEW_CONTRACT


def test_json_visual_reviewer_rejects_any_smiles_or_release_field(tmp_path) -> None:
    worker = tmp_path / "bad_reviewer.py"
    worker.write_text(
        "import json, sys\n"
        "json.loads(sys.stdin.read())\n"
        "print(json.dumps({'status': 'SUCCESS', 'review': {'outcome': 'VISUAL_EXACT_MATCH', 'new_smiles': 'CCO'}}))\n",
        encoding="utf-8",
    )
    result = JsonCommandVisualReviewer((sys.executable, str(worker))).review({"review_id": "blind", "bundle_version": TOPOLOGY_REVIEW_CONTRACT, "source_observation_task": {}, "candidate_comparison_task": {}, "images": []})
    assert result.status == "SCOPE_VIOLATION"
    assert result.review is None


def test_json_visual_reviewer_receives_blinded_bundle_and_returns_only_checks(tmp_path) -> None:
    worker = tmp_path / "reviewer.py"
    worker.write_text(
        "import json, sys\n"
        "request = json.loads(sys.stdin.read())\n"
        "if request['operation'] == 'visual_source_observation':\n"
        "    assert 'bundle' not in request\n"
            "    print(json.dumps({'status': 'SUCCESS', 'source_aromaticity_observations': [], 'source_anchor_observations': [], 'source_stereo_observations': []}))\n"
        "else:\n"
        "    assert request['bundle']['arbitration_summary']['ocrs_model_origin_visible'] is False\n"
            "    print(json.dumps({'status': 'SUCCESS', 'review': {'connectivity_review_status': 'CONNECTIVITY_VISUAL_PASS', 'stereo_review_status': 'STEREO_NOT_APPLICABLE', 'stereo_geometry_observations': [], 'semantic_evidence_assessments': [], 'depiction_equivalence_status': 'DEPICTION_EQUIVALENT', 'mismatch_categories': [], 'anchor_comparisons': [], 'subgraph_equivalence': {'subgraph_equivalence_status': 'NOT_APPLICABLE', 'exchangeable_subgraph_pairs': [], 'non_equivalent_subgraph_conflicts': []}, 'mismatch_evidence': [], 'missing_in_render': [], 'extra_in_render': [], 'unexplained_differences': [], 'confidence': 0.9, 'reviewer_model': 'test', 'prompt_version': 'visual-review-v6-semantic-structural-audit'}}))\n",
        encoding="utf-8",
    )
    result = JsonCommandVisualReviewer((sys.executable, str(worker))).review(
        {"review_id": "blind", "bundle_version": TOPOLOGY_REVIEW_CONTRACT, "arbitration_summary": {"ocrs_model_origin_visible": False}, "source_observation_task": {}, "candidate_comparison_task": {}, "images": []}
    )
    assert result.status == "SUCCESS"
    assert result.review and result.review["connectivity_review_status"] == "CONNECTIVITY_VISUAL_PASS"
