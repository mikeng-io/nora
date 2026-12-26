"""The gate's root answers: alive while it runs, ready only when it can wake and tell, and
numbers that name nobody."""

# ruff: noqa: S101, S106 - synthetic protocol tests use assertions and a fake credential.

import pytest
from aiohttp.test_utils import TestClient, TestServer
from wakegate.__main__ import build_config
from wakegate.selftest import SelfTestResult
from wakegate.service import Config, Speaker, WakeService


@pytest.mark.parametrize(("model", "credential", "missing"), [
    (True, "its-own", None), (False, "its-own", "wake model"),
    (True, "", "VOICE_WAKE_CREDENTIAL")])
async def test_it_is_ready_only_when_it_can_wake_and_tell_and_names_what_is_missing(
        tmp_path, model, credential, missing):
    path = tmp_path / "model.onnx"
    if model:
        path.write_bytes(b"stub")
    svc = WakeService(Config(model_path=str(path), nora_credential=credential, bridge_token="t"))

    async with TestClient(TestServer(svc.probes())) as client:
        assert (await client.get("/live")).status == 200
        ready = await client.get("/ready")
        assert ready.status == (200 if missing is None else 503)
        if missing is not None:
            assert missing in (await ready.json())["reason"]


async def test_it_is_ready_without_a_credential_where_no_server_has_a_voice(tmp_path):
    config = tmp_path / "config.toml"
    config.write_text("[speech.tts]\nsidecars = []\n", encoding="utf-8")
    assert WakeService(build_config(config, env={})).missing() is None

    config.write_text('[[speech.tts.sidecars]]\nguild = "100000000000000203"\n', encoding="utf-8")
    assert WakeService(build_config(config, env={})).missing() is not None


def test_the_metrics_keep_a_failed_self_test_apart_from_one_that_did_not_run():
    svc = WakeService(Config(model_path="/nonexistent", bridge_token="t"))
    assert 'nora_wake_self_test{status="none"} 1\n' in svc.metrics()

    svc._selftest = SelfTestResult(
        status="fail", peak=0.1, threshold=0.5, detail="made up", elapsed_ms=1.0)
    assert 'nora_wake_self_test{status="fail"} 1\n' in svc.metrics()
    assert 'nora_wake_self_test{status="none"} 0\n' in svc.metrics()


async def test_the_metrics_name_no_server_and_nobody():
    svc = WakeService(Config(model_path="/nonexistent", bridge_token="t"))
    speaker = Speaker("100000000000000203", "100000000000000401", "100000000000000501")
    svc._users[speaker] = object()  # type: ignore[assignment]

    async with TestClient(TestServer(svc.probes())) as client:
        said = await client.get("/metrics")
        text = await said.text()

    assert said.status == 200
    assert "nora_wake_gates 1\n" in text
    assert not any(part in text for part in speaker)
