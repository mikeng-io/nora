"""The `[live_call]` settings, and the call host that starts only with all it needs."""

from __future__ import annotations

import re
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import WSServerHandshakeError
from pydantic import ValidationError

from nora.app.api import build_private_door
from nora.app.call_host_process import CallHostProcess, CallHostStartupError, serve_host
from nora.calls import wire
from nora.config.live_call import LiveCallConfig, check_live_call
from nora.domain.api import ContractName, ServiceRegistration
from nora.obs.metrics import Metrics
from nora.web.v1.services import Services, issue_service_credential
from tests.builders import override_config

ON = LiveCallConfig(enabled=True, people=("ada",))
SEEING = LiveCallConfig(enabled=True, people=("ada",), recognition=True)


def test_calls_are_off_and_offered_to_nobody_by_default(example_config) -> None:
    assert example_config.live_call.enabled is False
    assert example_config.live_call.people == ()
    assert example_config.live_call.recognition is False


@pytest.mark.parametrize(("settings", "said"), [
    ({"enabled": True}, "needs people"),
    ({"quiet_seconds": 20, "notice_seconds": 20}, "shorter than quiet_seconds"),
    ({"host_url": "https://calls.example.com/path"}, "host_url must be an http address"),
    ({"nora_url": "nora:9110"}, "nora_url must be an http address"),
])
def test_settings_that_cannot_work_are_refused(settings, said) -> None:
    with pytest.raises(ValidationError, match=re.escape(said)):
        LiveCallConfig(**settings)


def _whole(**changes: Any) -> SimpleNamespace:
    given = {"checks": False, "private_host": "0.0.0.0",
             "public": True, "faces": True,
             "collections": ("voice.live-passes",), **changes}
    return SimpleNamespace(
        content_checks=SimpleNamespace(enabled=given["checks"]),
        media=SimpleNamespace(recognition=SimpleNamespace(enabled=given["faces"])),
        api=SimpleNamespace(
            private_host=given["private_host"],
            public=SimpleNamespace(enabled=given["public"]),
            services={} if given["collections"] is None else {
                "call-host": SimpleNamespace(collections=given["collections"])}))


@pytest.mark.parametrize(("settings", "changes", "said"), [
    (ON, {"checks": True}, "[content_checks]"), (ON, {"public": False}, "[api.public]"),
    (ON, {"private_host": "127.0.0.1"}, "private_host"),
    (SEEING, {"faces": False}, "[media.recognition]"),
    (ON, {"collections": None}, "[api.services.call-host]"),
    (ON, {"collections": ("voice.transcripts",)}, "voice.live-passes"),
])
def test_calls_are_refused_beside_what_they_cannot_be_had_with(settings, changes, said) -> None:
    check_live_call(settings, _whole())
    with pytest.raises(ValueError, match=re.escape(said)):
        check_live_call(settings, _whole(**changes))
    check_live_call(LiveCallConfig(), _whole(**changes))  # off, they are in nobody's way


GOOGLE = "GOOGLE_CLOUD_SERVICE_ACCOUNT_JSON"
DOOR = "CALL_HOST_DOOR_RECOGNISER"
OWN = "CALL_HOST_CREDENTIAL"


@pytest.fixture
def host_config(example_config, monkeypatch):
    """The settings a host starts with, with the values `values` gives in place of the secrets."""
    google = SimpleNamespace(project_id="generated-project")
    monkeypatch.setattr("nora.app.call_host_process.load_google_cloud_credentials",
                        lambda _settings, values, feature: google if values.get(GOOGLE) else None)
    credential, recogniser = issue_service_credential()

    def build(**values: str) -> Any:
        held = {GOOGLE: "{}", DOOR: recogniser, OWN: credential, **values}
        config = override_config(example_config, {"live_call": ON})
        config._credentials = held
        return config

    return build


@pytest.mark.parametrize(("name", "said"), [
    (GOOGLE, "[google_cloud]"), (DOOR, DOOR), (OWN, f"{OWN} is unset")])
def test_the_call_host_does_not_start_without_a_credential(host_config, name, said) -> None:
    CallHostProcess(host_config(), host="127.0.0.1", port=0)
    with pytest.raises(CallHostStartupError, match=re.escape(said)):
        CallHostProcess(host_config(**{name: ""}), host="127.0.0.1", port=0)


async def test_while_calls_are_off_a_registered_call_host_finds_a_closed_line(
        example_config, aiohttp_client) -> None:
    credential, recogniser = issue_service_credential()
    line = wire.passes(example_config.live_call, engine=None, access=None, policy=None,
                       records=None, metrics=None, owe=None, may_write=None)
    client = await aiohttp_client(build_private_door(
        routes=(), metrics=Metrics(), token="", line=line, services=Services([(
            ServiceRegistration(name="call-host", contracts=frozenset({ContractName.VOICE}),
                                collections=frozenset({"voice.live-passes"})), recogniser)])))
    with pytest.raises(WSServerHandshakeError) as refused:
        await client.ws_connect(line.path, headers={"Authorization": f"Bearer {credential}"})
    assert refused.value.status == 404


async def test_the_call_host_answers_1_while_calls_are_off(example_config_path) -> None:
    assert await serve_host(example_config_path, host="127.0.0.1", port=0) == 1
