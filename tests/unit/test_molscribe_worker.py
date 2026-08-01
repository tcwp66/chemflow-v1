from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image

from chem_workflow.modules.ocsr.adapters import PersistentMolScribeWorkerAdapter


def test_persistent_worker_loads_once_and_audits_each_request(tmp_path: Path) -> None:
    counter = tmp_path / "starts.txt"
    worker = tmp_path / "worker.py"
    worker.write_text(
        "import argparse,json,sys\n"
        f"open({str(counter)!r}, 'a', encoding='utf-8').write('start\\n')\n"
        "p=argparse.ArgumentParser(); p.add_argument('--checkpoint'); p.parse_args()\n"
        "print(json.dumps({'status':'READY','runtime':{'model_load_seconds':0.2,'warmup_seconds':0.01}}),flush=True)\n"
        "for line in sys.stdin:\n"
        " r=json.loads(line); print(json.dumps({'request_id':r['request_id'],'status':'SUCCESS','raw_smiles':'CCO','model_confidence':0.9,'model_version':'test','runtime':{'model_load_seconds':0.2,'warmup_seconds':0.01,'inference_seconds':0.003}}),flush=True)\n",
        encoding="utf-8",
    )
    checkpoint = tmp_path / "checkpoint.bin"; checkpoint.write_bytes(b"immutable")
    image = tmp_path / "crop.png"; Image.new("RGB", (20, 20), "white").save(image)
    adapter = PersistentMolScribeWorkerAdapter(command=(sys.executable, str(worker)), checkpoint_path=checkpoint, startup_timeout_seconds=5, inference_timeout_seconds=5)
    results = [adapter.run(image, ("RGB", "GRAY", "DENOISE")[index % 3], {"request_id": f"r{index}"}) for index in range(1, 7)]
    config = adapter.provenance_config(); adapter.close()
    assert all(result.status == "SUCCESS" for result in results)
    assert results[0].runtime_metadata and results[0].runtime_metadata["inference_seconds"] == 0.003
    assert config["worker_request_count"] == 6
    assert config["worker_restart_count"] == 0
    assert counter.read_text(encoding="utf-8").splitlines() == ["start"]
