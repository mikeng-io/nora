"""Generic media provider endpoints, safety refusals and silent-drop guards."""

from __future__ import annotations

import base64
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from openai import AsyncOpenAI

from nora.config import Config, ConfigError, load
from nora.config_models import ProviderConfig
from nora.domain.media import MediaBlob
from nora.domain.ports import MediaDescription, MediaLookup
from nora.infra.vision import VisionClient
from nora.ingest.comprehension import FINAL_REASONS, MediaComprehension, Subject

RED_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAAC0lEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def _base_tree(example_config_path):
    cfg = load(example_config_path, require_secrets=False)
    data = cfg.model_dump(mode="python", exclude_unset=True)
    data["providers"] = {
        "gw": {
            "base_url": "https://gw.invalid/v1",
            "api_key_env": "GW_KEY",
            "headers": {"x-tenant": "nora"},
            "session_header": "x-req-session",
            "accepts": ["image", "audio", "video"],
        },
        "images_only": {
            "base_url": "https://img.invalid/v1",
            "api_key_env": "IMG_KEY",
            "accepts": ["image"],
        },
    }
    data["llm"]["provider"] = "gw"
    return data


def test_provider_config_rejects_authorization_header_and_bedrock_media_fields():
    with pytest.raises(ValueError, match="Authorization"):
        ProviderConfig(
            base_url="https://gw.invalid/v1",
            api_key_env="GW_KEY",
            headers={"Authorization": "Bearer leaked"},
        )
    with pytest.raises(ValueError, match="session_header"):
        ProviderConfig(
            base_url="https://gw.invalid/v1",
            api_key_env="GW_KEY",
            session_header="Authorization",
        )
    with pytest.raises(ValueError, match="headers"):
        ProviderConfig(
            api="bedrock-converse",
            region="ap-southeast-1",
            headers={"x-custom": "1"},
        )
    with pytest.raises(ValueError, match="accepts"):
        ProviderConfig(
            api="bedrock-converse",
            region="ap-southeast-1",
            accepts=("image",),
        )
    bedrock = ProviderConfig(api="bedrock-converse", region="ap-southeast-1")
    assert bedrock.media_modalities == ()


@pytest.mark.parametrize("legacy", ["omniroute", "kimi", "opencode-go", "undeclared"])
def test_undeclared_media_provider_is_refused_at_start(example_config_path, legacy):
    data = _base_tree(example_config_path)
    data["media"]["describe"]["video"] = {
        "enabled": True, "model": "v-model", "provider": legacy,
    }
    with pytest.raises(ValueError, match="unknown media model provider"):
        Config.model_validate(data, context={"base": example_config_path.parent})


def test_provider_accepts_refuses_unsupported_explicit_and_inherited_modality(
    example_config_path,
):
    data = _base_tree(example_config_path)
    data["media"]["describe"]["video"] = {
        "enabled": True, "model": "v-model", "provider": "images_only",
    }
    with pytest.raises(ValueError, match="does not accept video"):
        Config.model_validate(data, context={"base": example_config_path.parent})

    inherited = _base_tree(example_config_path)
    inherited["model_routes"] = {
        "vision": {"provider": "images_only", "model": "vision-model"},
    }
    inherited["media"]["describe"]["audio"] = {"enabled": True, "model": "a-model"}
    with pytest.raises(ValueError, match="does not accept audio"):
        Config.model_validate(inherited, context={"base": example_config_path.parent})


def test_default_media_provider_inherits_vision_route_and_maps_headers(
    example_config_path, monkeypatch,
):
    from nora.app.composition_media import (
        _describe_models,
        _describe_providers,
        _direct_describer_clients,
    )
    from nora.app.composition_models import lane

    monkeypatch.setenv("GW_KEY", "synthetic-gw")
    monkeypatch.setenv("IMG_KEY", "synthetic-img")
    data = _base_tree(example_config_path)
    data["model_routes"] = {"vision": {"provider": "gw", "model": "nora-media"}}
    data["media"]["describe"] = {
        "image": {"enabled": True, "model": "ignored-by-vision-route"},
        "audio": {"enabled": True, "model": "direct-audio", "provider": "gw"},
        "video": {"enabled": True, "model": "ignored-by-vision-route"},
    }
    cfg = Config.model_validate(data, context={"base": example_config_path.parent})
    assert _describe_models(cfg) == {
        "image": "nora-media", "audio": "direct-audio", "video": "nora-media",
    }
    assert _describe_providers(cfg) == {"image": "", "audio": "gw", "video": ""}
    clients = _direct_describer_clients(cfg)
    assert set(clients) == {"gw"}
    wired = lane(cfg)
    assert wired.model_client_for("vision") is wired.client


async def test_configured_headers_and_session_header_arrive_on_wire(
    example_config_path, monkeypatch,
):
    from nora.app.composition_media import _direct_describer_clients

    seen_headers: list[dict[str, str]] = []

    async def handler(request: web.Request) -> web.Response:
        seen_headers.append({k.lower(): v for k, v in request.headers.items()})
        return web.json_response({
            "id": "cmpl-1", "object": "chat.completion", "created": 0, "model": "m",
            "choices": [{
                "index": 0, "finish_reason": "stop",
                "message": {"role": "assistant", "content": "ok"},
            }],
            "usage": {"prompt_tokens": 220, "completion_tokens": 4, "total_tokens": 224},
        })

    app = web.Application()
    app.router.add_post("/v1/chat/completions", handler)
    server = TestServer(app)
    await server.start_server()
    try:
        monkeypatch.setenv("GW_KEY", "synthetic-gw")
        data = _base_tree(example_config_path)
        data["providers"]["gw"]["base_url"] = str(server.make_url("/v1"))
        data["media"]["describe"]["image"] = {
            "enabled": True, "model": "m", "provider": "gw",
        }
        cfg = Config.model_validate(data, context={"base": example_config_path.parent})
        built = _direct_describer_clients(cfg)["gw"]
        client = VisionClient(
            client=AsyncOpenAI(
                base_url=str(server.make_url("/v1")), api_key="unused", max_retries=0,
            ),
            direct_clients={"gw": built.with_options(max_retries=0)},
            model="m", max_tokens=256, reasoning_effort="low",
            max_bytes=8 * 1024 * 1024, timeout_seconds=5.0, loop_timeout_seconds=300.0,
        )
        for _ in range(2):
            res = await client.describe(data=RED_PNG, media_type="image/png", provider="gw")
            assert res.available is True
        assert all(h.get("x-tenant") == "nora" for h in seen_headers)
        sessions = [h.get("x-req-session", "") for h in seen_headers]
        assert all(s.startswith("ses_") for s in sessions)
        assert len(set(sessions)) == 2
    finally:
        await server.close()


@pytest.mark.parametrize("payload", [
    {"choices": [{"index": 0, "finish_reason": "content_filter",
                  "message": {"role": "assistant", "content": "partial"}}]},
    {"choices": [{"index": 0, "finish_reason": "content_filter: SAFETY",
                  "message": {"role": "assistant", "content": ""}}]},
    {"choices": [{"index": 0, "finish_reason": "recitation",
                  "message": {"role": "assistant", "content": "blocked"}}]},
    {"choices": [{"index": 0, "finish_reason": "stop",
                  "message": {"role": "assistant", "content": "", "refusal": "policy"}}]},
    {"choices": []},
])
async def test_refusals_and_empty_choices_are_unavailable_refused_without_retry(payload):
    calls = 0

    async def handler(_request: web.Request) -> web.Response:
        nonlocal calls
        calls += 1
        return web.json_response({
            "id": "cmpl-1", "object": "chat.completion", "created": 0, "model": "m",
            **payload,
        })

    app = web.Application()
    app.router.add_post("/v1/chat/completions", handler)
    server = TestServer(app)
    await server.start_server()
    try:
        client = VisionClient(
            client=AsyncOpenAI(base_url=str(server.make_url("/v1")), api_key="k", max_retries=0),
            model="m", max_tokens=256, reasoning_effort="low",
            max_bytes=8 * 1024 * 1024, timeout_seconds=5.0, loop_timeout_seconds=300.0,
        )
        res = await client.describe(data=RED_PNG, media_type="image/png")
        assert res.available is False
        assert res.reason == "refused"
        assert res.description == ""
        assert calls == 1
    finally:
        await server.close()


@pytest.mark.parametrize(("media_type", "prompt_tokens", "expect_ok"), [
    ("audio/ogg", 43, False),   # prompt-only / stub tokens: audio dropped by gateway
    ("audio/ogg", 54, False),   # upper bound observed when combo audio bridge stripped audio
    ("audio/ogg", 108, True),   # real 2s audio tokens arrived
    ("audio/ogg", 177, True),   # real mp3 audio tokens arrived
    ("video/mp4", 65, False),   # prompt-only tokens: video dropped by gateway
    ("video/mp4", 448, True),   # real video tokens arrived
    ("audio/ogg", None, True),  # endpoint omits usage: cannot prove drop
])
async def test_silent_drop_guard_catches_text_only_audio_and_video_usage(
    media_type, prompt_tokens, expect_ok,
):
    calls = 0

    async def handler(_request: web.Request) -> web.Response:
        nonlocal calls
        calls += 1
        body = {
            "id": "cmpl-1", "object": "chat.completion", "created": 0, "model": "m",
            "choices": [{
                "index": 0, "finish_reason": "stop",
                "message": {"role": "assistant", "content": "Invented barking dog."},
            }],
        }
        if prompt_tokens is not None:
            body["usage"] = {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": 12,
                "total_tokens": prompt_tokens + 12,
            }
        return web.json_response(body)

    app = web.Application()
    app.router.add_post("/v1/chat/completions", handler)
    server = TestServer(app)
    await server.start_server()
    try:
        client = VisionClient(
            client=AsyncOpenAI(base_url=str(server.make_url("/v1")), api_key="k", max_retries=0),
            model="m", max_tokens=256, reasoning_effort="low",
            max_bytes=8 * 1024 * 1024, timeout_seconds=5.0, loop_timeout_seconds=300.0,
        )
        res = await client.describe(
            data=b"synthetic-bytes", media_type=media_type, prompt="Describe this media.",
        )
        assert res.available is expect_ok
        if expect_ok:
            assert res.description == "Invented barking dog."
        else:
            assert res.reason == "media_dropped"
            assert calls == 1
    finally:
        await server.close()


async def test_refused_reading_is_final_in_owed_readings():
    assert "refused" in FINAL_REASONS
    put_back_calls: list[dict] = []

    class _FakeOwed:
        async def take_turn(self, **_kw):
            return SimpleNamespace(until_ms=10_000, looks=0, since_ms=0)

        async def put_back(self, **kw):
            put_back_calls.append(kw)

    class _FakeStore:
        async def lookup(self, **_kw):
            return MediaLookup(available=True, objects={})

    class _FakeBlobs:
        async def get(self, **_kw):
            return RED_PNG

    class _FakeInterpreter:
        async def describe(self, **_kw):
            return MediaDescription(available=False, reason="refused")

    class _Metrics:
        def inc(self, *_a, **_kw): ...
        def observe(self, *_a, **_kw): ...

    comp = MediaComprehension(
        blobs=_FakeBlobs(),
        store=_FakeStore(),
        interpreter=_FakeInterpreter(),
        metrics=_Metrics(),
        spawn=lambda _c: None,
        owed=_FakeOwed(),
        clock=lambda: 1.0,
    )
    subject = Subject(
        blob=MediaBlob(sha256="a" * 64, media_type="image/png", size=len(RED_PNG)),
        label="image",
    )
    await comp._put_back(
        _FakeOwed(), subject, SimpleNamespace(until_ms=10_000, looks=0, since_ms=0), "refused",
    )
    assert len(put_back_calls) == 1
    assert put_back_calls[0]["due_ms"] is None
    assert put_back_calls[0]["reason"] == "refused"


def test_config_schema_maps_media_provider_errors_to_media_describe(example_config_path):
    from nora.subject.config_schema import validate_config

    data = _base_tree(example_config_path)
    data["media"]["describe"]["video"] = {
        "enabled": True, "model": "v-model", "provider": "omniroute",
    }
    with pytest.raises(ConfigError, match=r"media\.describe"):
        validate_config(data, base=example_config_path.parent)
