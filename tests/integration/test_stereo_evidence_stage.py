from __future__ import annotations

import json
import sys
from pathlib import Path

from chem_workflow.modules.stereo_evidence import JsonCommandStereoAuditor, StereoEvidenceResolver, StereoEvidenceSettings
from chem_workflow.orchestration.checkpoint import run_external_stage
from chem_workflow.orchestration.run_context import RunContext
from chem_workflow.schemas import SCHEMA_REGISTRY
from chem_workflow.schemas.common import validate_artifact
from chem_workflow.statuses.common import ModuleStatus


def _write(path: Path, value: object) -> Path:
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


def test_stereo_evidence_external_stage_writes_valid_envelope_and_projection(tmp_path, default_config) -> None:
    doc = "paper"
    layout = _write(tmp_path / "layout.json", {"document_id": doc, "pages": [{"page_number": 1, "text_blocks": [{"block_id": "t1", "bbox": [0, 0, 10, 10], "source_type": "NATIVE_TEXT", "content": "Product 2a was assigned as the R enantiomer."}], "captions": [], "table_blocks": []}]})
    semantics = _write(tmp_path / "semantics.json", {"document_id": doc, "evidence_records": []})
    mapping = _write(tmp_path / "mapping.json", {"document_id": doc, "mappings": []})
    resolved = _write(tmp_path / "resolved.json", {"document_id": doc, "structures": [{"structure_id": "s1", "segment_id": "seg1", "compound_label": "2a"}]})
    validated = _write(tmp_path / "validated.json", {"document_id": doc, "structures": [{"structure_id": "s1", "segment_id": "seg1", "compound_label": "2a", "canonical_smiles_isomeric": "C[C@H](F)Cl", "release_connectivity": True, "release_stereo": False, "evidence_refs": ["v1"]}]})
    visual = _write(tmp_path / "visual.json", {"document_id": doc, "reviews": [{"structure_id": "s1", "visual_stereo_status": "PASS", "visual_stereo_pass": True, "stereo_match": True, "evidence_refs": ["visual-1"], "review_bundle_path": None, "original_crop_path": None, "structure_crop_path": None, "context_crop_path": None, "visual_outcome": "VISUAL_EXACT_MATCH", "review_status": "VISUAL_REVIEW_PASS"}]})
    root = Path(__file__).resolve().parents[2]
    module = StereoEvidenceResolver(
        StereoEvidenceSettings(layout, semantics, mapping, resolved, validated, visual),
        auditor=JsonCommandStereoAuditor((sys.executable, str(root / "tools" / "local_rdkit_stereo_audit_runner.py"))),
    )
    context = RunContext("stereo-integration", tmp_path / "run", default_config)
    result = run_external_stage(context=context, module=module, explicit_inputs={"layout": layout, "semantics": semantics, "mapping": mapping, "resolved": resolved, "validated": validated, "visual": visual})
    assert result.status is ModuleStatus.SUCCESS
    validate_artifact(result.artifact, SCHEMA_REGISTRY["chem_workflow.stereo_evidence"])
    projection = context.artifact_dir / "stereo_evidence" / "stereo_evidence.json"
    envelope = context.artifact_dir / "stereo_evidence" / "stereo_evidence.artifact.json"
    assert projection.is_file() and envelope.is_file()
    assert json.loads(projection.read_text(encoding="utf-8"))["records"][0]["release_stereo"] is True
