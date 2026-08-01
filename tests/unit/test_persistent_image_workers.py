from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from chem_workflow.cli import build_parser, command_reaction_topology, command_structure_segments
from chem_workflow.modules.structure_segmenter.decimer_adapter import (
    JsonCommandDecimerSegmentationAdapter,
    PersistentJsonlDecimerSegmentationAdapter,
)
from chem_workflow.modules.structure_segmenter.segmentation_adapter import DecimerStructureSegmenter, SegmentationSettings
from chem_workflow.modules.topology_parser.openchemie_adapter import (
    JsonCommandOpenChemIEImageAdapter,
    OpenChemIEMolDetectHttpAdapter,
    PersistentJsonlOpenChemIEImageAdapter,
)
from chem_workflow.modules.topology_parser.topology_adapter import OpenChemIEReactionTopologyParser, TopologySettings
from chem_workflow.io import sha256_file
from chem_workflow.orchestration.run_context import RunContext


_WORKER = r'''
import argparse, hashlib, json, pathlib, sys, time

def digest(value):
    raw=json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()

p=argparse.ArgumentParser()
p.add_argument("--model",type=pathlib.Path,required=True)
p.add_argument("--kind",choices=("topology","decimer"),required=True)
p.add_argument("--marker",type=pathlib.Path)
p.add_argument("--sleep",type=float,default=0)
p.add_argument("--mode",choices=("normal","invalid_utf8","exit","malformed","hash_mismatch","failure_bound","failure_unbound","ready_mismatch"),default="normal")
a=p.parse_args()
model_hash=hashlib.sha256(a.model.read_bytes()).hexdigest()
ready_fingerprint="0"*64 if a.mode == "ready_mismatch" else digest(sorted([model_hash]))
print(json.dumps({"status":"READY","protocol_version":"chemflow-persistent-jsonl-1.0","model_fingerprint":ready_fingerprint,"runtime":{"model_load_seconds":0.01,"model_load_count":1}}),flush=True)
print("fixture worker ready",file=sys.stderr,flush=True)
for line in sys.stdin:
    request=json.loads(line)
    if a.sleep:
        time.sleep(a.sleep)
    request_id=request["request_id"]
    if a.marker is not None and not a.marker.exists():
        a.marker.write_text("first-process-failed",encoding="utf-8")
        request_id="wrong-request-id"
    if a.mode == "invalid_utf8":
        sys.stdout.buffer.write(b"\xff\n"); sys.stdout.buffer.flush(); continue
    if a.mode == "exit":
        raise SystemExit(7)
    image_sha256="b"*64 if a.mode == "hash_mismatch" else request["image_sha256"]
    if a.mode in ("failure_bound","failure_unbound"):
        image_sha256=request["image_sha256"] if a.mode == "failure_bound" else "b"*64
        if a.kind == "topology":
            response={"request_id":request_id,"image_sha256":image_sha256,"status":"MODEL_INFERENCE_FAILED","structure_regions":[],"arrows":[],"condition_regions":[],"label_observations":[],"reaction_candidates":[],"runtime":{}}
        else:
            response={"request_id":request_id,"image_sha256":image_sha256,"status":"MODEL_INFERENCE_FAILED","instances":[],"runtime":{}}
        print(json.dumps(response),flush=True); continue
    if a.kind == "topology":
        regions=[1] if a.mode == "malformed" else [{"bbox":[0.1,0.1,0.2,0.2]}]
        response={"request_id":request_id,"image_sha256":image_sha256,"status":"CANDIDATES_PARTIAL","structure_regions":regions,"arrows":[],"condition_regions":[],"label_observations":[],"reaction_candidates":[],"runtime":{"inference_seconds":0.02}}
    else:
        instances=[1] if a.mode == "malformed" else [{"raw_mask_png_base64":"fixture","expanded_mask_png_base64":"fixture"}]
        response={"request_id":request_id,"image_sha256":image_sha256,"status":"CANDIDATES_AVAILABLE","instances":instances,"runtime":{"inference_seconds":0.03}}
    print(json.dumps(response),flush=True)
'''


def _fixture(tmp_path: Path, *, kind: str, marker: Path | None = None, sleep: float = 0, mode: str = "normal") -> tuple[tuple[str, ...], Path]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    script = tmp_path / "worker.py"
    script.write_text(_WORKER, encoding="utf-8")
    model = tmp_path / "weights.bin"
    model.write_bytes(b"pinned-model")
    command = [sys.executable, "-X", "utf8", str(script), "--model", str(model), "--kind", kind]
    if marker is not None:
        command.extend(["--marker", str(marker)])
    if sleep:
        command.extend(["--sleep", str(sleep)])
    if mode != "normal":
        command.extend(["--mode", mode])
    return tuple(command), model


def _image_request(request_id: str) -> dict[str, str]:
    return {"request_id": request_id, "image_sha256": "a" * 64}


def test_persistent_topology_worker_reuses_process_and_records_fingerprints(tmp_path: Path) -> None:
    command, model = _fixture(tmp_path, kind="topology")
    adapter = PersistentJsonlOpenChemIEImageAdapter(
        command,
        model_paths=(model,),
        startup_timeout_seconds=5,
        inference_timeout_seconds=5,
    )
    try:
        first = adapter.extract(_image_request("figure-alpha"))
        second = adapter.extract(_image_request("figure-beta"))
        config = adapter.provenance_config()
    finally:
        adapter.close()

    assert first.status == second.status == "CANDIDATES_PARTIAL"
    assert first.structure_regions == [{"bbox": [0.1, 0.1, 0.2, 0.2]}]
    assert second.backend["runtime"]["worker_request_count"] == 2
    assert config["worker_start_count"] == 1
    assert config["worker_restart_count"] == 0
    assert config["worker_request_count"] == 2
    assert config["command_fingerprint"]
    assert config["model_fingerprint"] == config["checkpoint_hash"]
    assert config["transport_source_sha256"]
    assert config["adapter_source_sha256"]
    assert "fixture worker ready" in config["stderr_tail"]


def test_persistent_decimer_worker_restarts_once_on_request_id_mismatch(tmp_path: Path) -> None:
    marker = tmp_path / "first-process.marker"
    command, model = _fixture(tmp_path, kind="decimer", marker=marker)
    adapter = PersistentJsonlDecimerSegmentationAdapter(
        command,
        model_paths=(model,),
        startup_timeout_seconds=5,
        inference_timeout_seconds=5,
    )
    try:
        result = adapter.extract(_image_request("segment-alpha"))
        config = adapter.provenance_config()
    finally:
        adapter.close()

    assert result.status == "CANDIDATES_AVAILABLE"
    assert len(result.instances) == 1
    assert config["worker_start_count"] == 2
    assert config["worker_restart_count"] == 1
    assert config["worker_attempt_count"] == 2
    assert config["worker_request_count"] == 1
    assert config["worker_failure_count"] == 1


def test_persistent_worker_timeout_is_explicit_after_one_restart(tmp_path: Path) -> None:
    command, model = _fixture(tmp_path, kind="decimer", sleep=2)
    adapter = PersistentJsonlDecimerSegmentationAdapter(
        command,
        model_paths=(model,),
        startup_timeout_seconds=5,
        inference_timeout_seconds=1,
    )
    try:
        result = adapter.extract(_image_request("segment-timeout"))
        config = adapter.provenance_config()
    finally:
        adapter.close()

    assert result.status == "TIMEOUT"
    assert result.instances == []
    assert result.issues[0]["code"] == "DECIMER_SEGMENTATION_WORKER_INFERENCE_TIMEOUT"
    assert config["worker_restart_count"] == 1
    assert config["worker_start_count"] == 2
    assert config["worker_failure_count"] == 2
    assert config["worker_total_transport_seconds"] >= 1.8


def test_cli_exposes_persistent_topology_and_segmentation_options(tmp_path: Path) -> None:
    parser = build_parser()
    topology = parser.parse_args(
        [
            "reaction-topology",
            "--document-layout", "layout.json",
            "--chemical-semantics", "semantics.json",
            "--openchemie-worker-command-json", '["python","worker.py","--serve"]',
            "--openchemie-worker-model-path", str(tmp_path / "rxnscribe.pth"),
            "--openchemie-runtime-manifest", str(tmp_path / "openchemie-runtime.json"),
            "--openchemie-worker-startup-timeout", "12",
            "--openchemie-worker-inference-timeout", "7",
        ]
    )
    segmentation = parser.parse_args(
        [
            "structure-segments",
            "--document-layout", "layout.json",
            "--reaction-topology", "topology.json",
            "--multimodal-mapping", "mapping.json",
            "--decimer-worker-command-json", '["python","worker.py","--serve"]',
            "--decimer-worker-model-path", str(tmp_path / "decimer.h5"),
            "--decimer-runtime-manifest", str(tmp_path / "decimer-runtime.json"),
            "--decimer-worker-startup-timeout", "15",
            "--decimer-worker-inference-timeout", "9",
        ]
    )
    endpoint = parser.parse_args(
        [
            "reaction-topology",
            "--document-layout", "layout.json",
            "--chemical-semantics", "semantics.json",
            "--openchemie-endpoint", "http://127.0.0.1:18101",
            "--openchemie-endpoint-manifest-sha256", "e" * 64,
            "--openchemie-endpoint-checkpoint-sha256", "f" * 64,
            "--openchemie-runtime-manifest", str(tmp_path / "http-runtime.json"),
        ]
    )

    assert topology.openchemie_worker_startup_timeout == 12
    assert topology.openchemie_worker_inference_timeout == 7
    assert topology.openchemie_runtime_manifest == tmp_path / "openchemie-runtime.json"
    assert segmentation.decimer_worker_startup_timeout == 15
    assert segmentation.decimer_worker_inference_timeout == 9
    assert segmentation.decimer_runtime_manifest == tmp_path / "decimer-runtime.json"
    assert endpoint.openchemie_endpoint_manifest_sha256 == "e" * 64
    assert endpoint.openchemie_endpoint_checkpoint_sha256 == "f" * 64


def test_cli_rejects_one_shot_image_models_without_explicit_compatibility_opt_in(tmp_path: Path) -> None:
    parser = build_parser()
    layout = tmp_path / "layout.json"
    semantics = tmp_path / "semantics.json"
    topology_path = tmp_path / "topology.json"
    mapping = tmp_path / "mapping.json"
    for path in (layout, semantics, topology_path, mapping):
        path.write_text("{}", encoding="utf-8")
    topology_args = parser.parse_args(
        [
            "reaction-topology",
            "--document-layout", str(layout),
            "--chemical-semantics", str(semantics),
            "--openchemie-command", "legacy-runner",
        ]
    )
    segment_args = parser.parse_args(
        [
            "structure-segments",
            "--document-layout", str(layout),
            "--reaction-topology", str(topology_path),
            "--multimodal-mapping", str(mapping),
            "--decimer-command", "legacy-runner",
        ]
    )

    with pytest.raises(SystemExit, match="compatibility-only"):
        command_reaction_topology(topology_args)
    with pytest.raises(SystemExit, match="compatibility-only"):
        command_structure_segments(segment_args)


def test_legacy_one_shot_image_adapters_remain_available() -> None:
    topology_code = (
        "import json,sys; request=json.load(sys.stdin); "
        "print(json.dumps({'request_id':request['request_id'],'image_sha256':request['image_sha256'],"
        "'status':'CANDIDATES_PARTIAL','structure_regions':[],"
        "'arrows':[],'condition_regions':[],'label_observations':[],'reaction_candidates':[],"
        "'runtime':{}}))"
    )
    decimer_code = (
        "import json,sys; request=json.load(sys.stdin); "
        "print(json.dumps({'request_id':request['request_id'],'image_sha256':request['image_sha256'],"
        "'status':'NO_STRUCTURES','instances':[],'runtime':{}}))"
    )

    topology = JsonCommandOpenChemIEImageAdapter((sys.executable, "-X", "utf8", "-c", topology_code), timeout_seconds=5)
    segmentation = JsonCommandDecimerSegmentationAdapter((sys.executable, "-X", "utf8", "-c", decimer_code), timeout_seconds=5)

    assert topology.extract(_image_request("legacy-topology")).status == "CANDIDATES_PARTIAL"
    assert segmentation.extract(_image_request("legacy-segmentation")).status == "NO_STRUCTURES"
    assert topology.provenance_config()["worker_mode"] == "ONE_SHOT_COMPATIBILITY"
    assert segmentation.provenance_config()["worker_mode"] == "ONE_SHOT_COMPATIBILITY"


def test_bundled_one_shot_runners_bind_explicit_model_asset_failures(tmp_path: Path) -> None:
    project = Path(__file__).resolve().parents[2]
    image = tmp_path / "figure.bin"
    image.write_bytes(b"fixture-image")
    request = {
        "request_id": "bundled-model-missing",
        "image_path": str(image),
        "image_sha256": sha256_file(image),
    }
    topology = JsonCommandOpenChemIEImageAdapter(
        (
            sys.executable,
            "-X",
            "utf8",
            str(project / "tools" / "local_openchemie_topology_runner.py"),
            "--rxnscribe-model",
            str(tmp_path / "missing-rxnscribe.pth"),
        ),
        timeout_seconds=5,
    )
    segmentation = JsonCommandDecimerSegmentationAdapter(
        (
            sys.executable,
            "-X",
            "utf8",
            str(project / "tools" / "local_decimer_segmentation_runner.py"),
            "--weights",
            str(tmp_path / "missing-decimer.h5"),
        ),
        timeout_seconds=5,
    )

    topology_result = topology.extract(request)
    segmentation_result = segmentation.extract(request)

    assert topology_result.status == "RXNSCRIBE_CHECKPOINT_MISSING"
    assert topology_result.issues[0]["code"] == "OPENCHEMIE_IMAGE_CANDIDATE_NO_RESULT"
    assert segmentation_result.status == "MODEL_ASSET_MISSING"
    assert segmentation_result.issues[0]["code"] == "DECIMER_SEGMENTATION_NO_RESULT"


def test_module_envelope_model_identity_uses_declared_worker_model_hash(tmp_path: Path) -> None:
    topology_command, topology_model = _fixture(tmp_path / "topology", kind="topology")
    decimer_command, decimer_model = _fixture(tmp_path / "decimer", kind="decimer")
    topology_manifest = tmp_path / "topology-runtime.json"
    decimer_manifest = tmp_path / "decimer-runtime.json"
    topology_manifest.write_text('{"runtime":"fixture"}', encoding="utf-8")
    decimer_manifest.write_text('{"runtime":"fixture"}', encoding="utf-8")
    topology = OpenChemIEReactionTopologyParser(
        TopologySettings(
            openchemie_worker_command=topology_command,
            openchemie_worker_model_paths=(topology_model,),
            openchemie_runtime_manifest_path=topology_manifest,
        )
    )
    segmentation = DecimerStructureSegmenter(
        SegmentationSettings(
            decimer_worker_command=decimer_command,
            decimer_worker_model_paths=(decimer_model,),
            decimer_runtime_manifest_path=decimer_manifest,
        )
    )

    topology_hashes = topology._model_weight_sha256()
    segmentation_hashes = segmentation._model_weight_sha256()

    assert topology_hashes["OpenChemIE-Image"] == topology.candidate_provider.worker.model_fingerprint
    assert segmentation_hashes["DECIMER-Image-Segmentation"] == segmentation.candidate_provider.worker.model_fingerprint


@pytest.mark.parametrize("stage", ["topology", "segmentation"])
def test_module_closes_persistent_worker_when_figure_processing_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stage: str) -> None:
    kind = "topology" if stage == "topology" else "decimer"
    command, model = _fixture(tmp_path / stage, kind=kind)
    if stage == "topology":
        adapter = PersistentJsonlOpenChemIEImageAdapter(command, model_paths=(model,), startup_timeout_seconds=5, inference_timeout_seconds=5)
        module = OpenChemIEReactionTopologyParser(TopologySettings(), candidate_provider=adapter)
    else:
        adapter = PersistentJsonlDecimerSegmentationAdapter(command, model_paths=(model,), startup_timeout_seconds=5, inference_timeout_seconds=5)
        module = DecimerStructureSegmenter(SegmentationSettings(), candidate_provider=adapter)
    adapter.worker.start()
    assert adapter.worker._process is not None

    def explode(*args: object, **kwargs: object) -> object:
        raise RuntimeError("figure processing failed")

    monkeypatch.setattr(module, "_execute_with_provider", explode)
    with pytest.raises(RuntimeError, match="figure processing failed"):
        module.execute(None, {})
    assert adapter.worker._process is None


@pytest.mark.parametrize(
    ("adapter_kind", "mode", "expected_code"),
    [
        ("topology", "invalid_utf8", "OPENCHEMIE_IMAGE_WORKER_INVALID_UTF8"),
        ("decimer", "exit", "DECIMER_SEGMENTATION_WORKER_EXITED"),
    ],
)
def test_persistent_transport_distinguishes_invalid_utf8_and_worker_exit(
    tmp_path: Path,
    adapter_kind: str,
    mode: str,
    expected_code: str,
) -> None:
    command, model = _fixture(tmp_path, kind=adapter_kind, mode=mode)
    if adapter_kind == "topology":
        adapter = PersistentJsonlOpenChemIEImageAdapter(
            command, model_paths=(model,), startup_timeout_seconds=5, inference_timeout_seconds=5
        )
    else:
        adapter = PersistentJsonlDecimerSegmentationAdapter(
            command, model_paths=(model,), startup_timeout_seconds=5, inference_timeout_seconds=5
        )
    try:
        result = adapter.extract(_image_request("transport-failure"))
        config = adapter.provenance_config()
    finally:
        adapter.close()

    assert result.issues[0]["code"] == expected_code
    assert config["worker_restart_count"] == 1
    assert config["worker_failure_count"] == 2


@pytest.mark.parametrize("kind", ["topology", "decimer"])
@pytest.mark.parametrize("mode", ["malformed", "hash_mismatch"])
def test_persistent_adapters_reject_malformed_or_unbound_success(
    tmp_path: Path,
    kind: str,
    mode: str,
) -> None:
    command, model = _fixture(tmp_path, kind=kind, mode=mode)
    if kind == "topology":
        adapter = PersistentJsonlOpenChemIEImageAdapter(
            command, model_paths=(model,), startup_timeout_seconds=5, inference_timeout_seconds=5
        )
    else:
        adapter = PersistentJsonlDecimerSegmentationAdapter(
            command, model_paths=(model,), startup_timeout_seconds=5, inference_timeout_seconds=5
        )
    try:
        result = adapter.extract(_image_request("strict-response"))
    finally:
        adapter.close()

    assert result.status == "INVALID_OUTPUT"
    assert "INVALID" in result.issues[0]["code"]


@pytest.mark.parametrize("kind", ["topology", "decimer"])
def test_failure_responses_are_also_bound_to_the_requested_image(tmp_path: Path, kind: str) -> None:
    bound_command, bound_model = _fixture(tmp_path / "bound", kind=kind, mode="failure_bound")
    unbound_command, unbound_model = _fixture(tmp_path / "unbound", kind=kind, mode="failure_unbound")
    adapter_type = (
        PersistentJsonlOpenChemIEImageAdapter
        if kind == "topology"
        else PersistentJsonlDecimerSegmentationAdapter
    )
    bound = adapter_type(bound_command, model_paths=(bound_model,), startup_timeout_seconds=5, inference_timeout_seconds=5)
    unbound = adapter_type(unbound_command, model_paths=(unbound_model,), startup_timeout_seconds=5, inference_timeout_seconds=5)
    try:
        bound_result = bound.extract(_image_request("bound-failure"))
        unbound_result = unbound.extract(_image_request("unbound-failure"))
    finally:
        bound.close()
        unbound.close()

    assert bound_result.status == "MODEL_INFERENCE_FAILED"
    assert "NO_RESULT" in bound_result.issues[0]["code"]
    assert unbound_result.status == "INVALID_OUTPUT"
    assert "INVALID" in unbound_result.issues[0]["code"]


def test_ready_model_fingerprint_mismatch_fails_closed(tmp_path: Path) -> None:
    command, model = _fixture(tmp_path, kind="topology", mode="ready_mismatch")
    adapter = PersistentJsonlOpenChemIEImageAdapter(
        command, model_paths=(model,), startup_timeout_seconds=5, inference_timeout_seconds=5
    )
    try:
        result = adapter.extract(_image_request("ready-mismatch"))
    finally:
        adapter.close()

    assert result.status == "FAILED"
    assert result.issues[0]["code"] == "OPENCHEMIE_IMAGE_WORKER_MODEL_FINGERPRINT_MISMATCH"


def test_settings_require_runtime_manifest_and_one_shot_opt_in(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="runtime manifest"):
        OpenChemIEReactionTopologyParser(TopologySettings(openchemie_command=("runner",)))
    with pytest.raises(ValueError, match="runtime manifest"):
        DecimerStructureSegmenter(SegmentationSettings(decimer_command=("runner",)))

    manifest = tmp_path / "runtime.json"
    manifest.write_text('{"runtime":"fixture"}', encoding="utf-8")
    with pytest.raises(ValueError, match="compatibility opt-in"):
        OpenChemIEReactionTopologyParser(
            TopologySettings(openchemie_command=("runner",), openchemie_runtime_manifest_path=manifest)
        )
    with pytest.raises(ValueError, match="compatibility opt-in"):
        DecimerStructureSegmenter(
            SegmentationSettings(decimer_command=("runner",), decimer_runtime_manifest_path=manifest)
        )


def test_configured_backends_require_matching_run_context_runtime_fingerprints(tmp_path: Path) -> None:
    manifest = tmp_path / "runtime.json"
    manifest.write_text('{"runtime":"fixture"}', encoding="utf-8")
    manifest_sha256 = sha256_file(manifest)
    topology = OpenChemIEReactionTopologyParser(
        TopologySettings(
            openchemie_command=("runner",),
            openchemie_runtime_manifest_path=manifest,
            allow_one_shot_compatibility=True,
        )
    )
    segmentation = DecimerStructureSegmenter(
        SegmentationSettings(
            decimer_command=("runner",),
            decimer_runtime_manifest_path=manifest,
            allow_one_shot_compatibility=True,
        )
    )
    empty_context = RunContext(run_id="missing", run_dir=tmp_path / "missing", config={})
    with pytest.raises(ValueError, match="runtime fingerprint"):
        topology._validate_runtime_fingerprints(empty_context)
    with pytest.raises(ValueError, match="runtime fingerprint"):
        segmentation._validate_runtime_fingerprint(empty_context)

    identity = {"manifest_path": str(manifest.resolve()), "manifest_sha256": manifest_sha256}
    topology._validate_runtime_fingerprints(
        RunContext(
            run_id="topology",
            run_dir=tmp_path / "topology-context",
            config={},
            runtime_fingerprints={"openchemie": identity, "rxnscribe": identity},
        )
    )
    segmentation._validate_runtime_fingerprint(
        RunContext(
            run_id="segmentation",
            run_dir=tmp_path / "segmentation-context",
            config={},
            runtime_fingerprints={"decimer_segmentation": identity},
        )
    )


def test_http_backend_requires_identity_and_validates_attestations(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    image = tmp_path / "figure.png"
    image.write_bytes(b"fixture-image")
    image_sha256 = sha256_file(image)
    checkpoint_sha256 = "c" * 64
    manifest = tmp_path / "service-manifest.json"
    manifest.write_text(json.dumps({"checkpoint_sha256": checkpoint_sha256}), encoding="utf-8")

    with pytest.raises(ValueError, match="service manifest path or manifest SHA-256"):
        OpenChemIEMolDetectHttpAdapter("http://127.0.0.1:18101")

    adapter = OpenChemIEMolDetectHttpAdapter(
        "http://127.0.0.1:18101",
        service_manifest_path=manifest,
    )

    class Response:
        def __init__(self, payload: dict[str, object]) -> None:
            self.payload = payload

        def __enter__(self) -> "Response":
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def read(self) -> bytes:
            return json.dumps(self.payload).encode("utf-8")

    def urlopen(request: object, timeout: int) -> Response:
        del timeout
        sent = json.loads(request.data.decode("utf-8"))
        return Response(
            {
                "status": "CANDIDATES_PARTIAL",
                "request_id": sent["request_id"],
                "image_sha256": sent["image"]["sha256"],
                "service_manifest_sha256": sha256_file(manifest),
                "checkpoint_sha256": checkpoint_sha256,
                "regions": [],
            }
        )

    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    result = adapter.extract(
        {
            "request_id": "http-bound",
            "image_path": str(image),
            "image_sha256": image_sha256,
        }
    )
    assert result.status == "CANDIDATES_PARTIAL"
    assert adapter.provenance_config()["checkpoint_hash"] == checkpoint_sha256

    sha_only_adapter = OpenChemIEMolDetectHttpAdapter(
        "http://127.0.0.1:18101",
        expected_service_manifest_sha256=sha256_file(manifest),
        expected_checkpoint_sha256=checkpoint_sha256,
    )
    sha_only_result = sha_only_adapter.extract(
        {
            "request_id": "http-sha-only",
            "image_path": str(image),
            "image_sha256": image_sha256,
        }
    )
    assert sha_only_result.status == "CANDIDATES_PARTIAL"

    manifest.write_text(json.dumps({"checkpoint_sha256": "d" * 64}), encoding="utf-8")
    mismatched = adapter.extract(
        {
            "request_id": "http-manifest-mismatch",
            "image_path": str(image),
            "image_sha256": image_sha256,
        }
    )
    assert mismatched.status == "INVALID_OUTPUT"
    assert mismatched.issues[0]["code"] == "OPENCHEMIE_MOLDETECT_MANIFEST_MISMATCH"
