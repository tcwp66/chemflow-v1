from __future__ import annotations

import sys
from pathlib import Path

from chem_workflow.modules.semantic_parser.openchemie_adapter import PersistentJsonOpenChemIETextAdapter
from chem_workflow.modules.semantic_parser.retriever import ReactionTextRetriever


_WORKER = """
import json, sys, time
print(json.dumps({'status':'READY','runtime':{'model_load_seconds':0.01}}, ensure_ascii=False), flush=True)
for line in sys.stdin:
    request=json.loads(line)
    if request.get('block_id') == 'slow':
        time.sleep(1)
    print(json.dumps({'status':'CANDIDATES_AVAILABLE','entities':[{'text':request['text']}],'relations':[], 'runtime':{'input_prepare_seconds':0.001,'inference_seconds':0.002,'postprocess_seconds':0.003}}, ensure_ascii=False), flush=True)
"""


def test_persistent_worker_preserves_windows_unicode_and_reports_warm_timings() -> None:
    adapter = PersistentJsonOpenChemIETextAdapter((sys.executable, "-X", "utf8", "-c", _WORKER), startup_timeout_seconds=5, inference_timeout_seconds=5)
    try:
        result = adapter.extract(block_id="unicode", text="α-酮的 H₂ 还原，温度 80 °C")
    finally:
        adapter.close()
    assert result.status == "CANDIDATES_AVAILABLE"
    assert result.candidates[0]["value"]["text"] == "α-酮的 H₂ 还原，温度 80 °C"
    assert result.backend["runtime"]["model_load_seconds"] == 0.01
    assert result.backend["runtime"]["inference_seconds"] == 0.002


def test_persistent_worker_timeout_is_explicit_not_empty_success() -> None:
    adapter = PersistentJsonOpenChemIETextAdapter((sys.executable, "-X", "utf8", "-c", _WORKER), startup_timeout_seconds=5, inference_timeout_seconds=0)
    try:
        result = adapter.extract(block_id="slow", text="α")
    finally:
        adapter.close()
    assert result.status == "TEXT_MODEL_TIMEOUT"
    assert result.candidates == []
    assert result.issues[0]["code"] == "TEXT_MODEL_TIMEOUT"


def test_retriever_bounds_long_non_ascii_model_window() -> None:
    text = "背景。" * 1000 + "化合物 2a was obtained from 1a under standard conditions, H₂ 70 atm. " + "尾部。" * 1000
    layout = {"pages": [{"text_blocks": [{"block_id": "b", "page_number": 1, "bbox": [0, 0, 1, 1], "block_type": "TEXT", "source_type": "PDF", "content": text}], "captions": [], "table_blocks": []}]}
    block = ReactionTextRetriever().retrieve(layout)[0]
    assert len(block.text) <= ReactionTextRetriever.max_model_window_characters
    assert "H₂" in block.text
    assert "BOUNDED_REACTION_WINDOW" in block.selection_reasons
