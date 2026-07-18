import csv
import json
from pathlib import Path

from chem_workflow.mocks import create_mock_registry
from chem_workflow.orchestration.pipeline import Pipeline
from chem_workflow.orchestration.run_context import RunContext
from chem_workflow.statuses.common import ModuleStatus


def test_mock_pipeline_builds_graph_before_partial_csv(tmp_path, default_config):
    context = RunContext("mock-e2e", tmp_path / "mock-e2e", default_config)
    run = Pipeline(create_mock_registry()).run(context, force=True)

    assert run.status == ModuleStatus.REVIEW_REQUIRED
    graph = run.results["reaction_graph"].artifact
    assert len(graph["data"]["nodes"]) == 2
    assert len(graph["data"]["edges"]) == 1
    assert all(node["structure"]["value"] is None for node in graph["data"]["nodes"])
    assert all(node["structure"]["status"] == "UNRESOLVED" for node in graph["data"]["nodes"])

    delivery = run.results["exporter"].artifact["data"]
    assert delivery["delivery_status"] == "PARTIAL"
    csv_path = Path(next(item["path"] for item in delivery["files"] if item["kind"] == "CSV"))
    provenance_path = Path(next(item["path"] for item in delivery["files"] if item["kind"] == "PROVENANCE_JSONL"))

    with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 1
    assert rows[0]["Reactant SMILES"] == ""
    assert rows[0]["Product SMILES"] == ""

    provenance_rows = [json.loads(line) for line in provenance_path.read_text(encoding="utf-8").splitlines()]
    reactant_state = next(item for item in provenance_rows if item["field"] == "Reactant SMILES")
    assert reactant_state["value"] is None
    assert reactant_state["status"] == "UNRESOLVED"
    assert reactant_state["reason"] == "ONE_OR_MORE_GRAPH_NODES_UNRESOLVED"

    manifest = json.loads((context.run_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["stages"]["reaction_graph"]["status"] == "REVIEW_REQUIRED"
    assert manifest["stages"]["exporter"]["status"] == "REVIEW_REQUIRED"
