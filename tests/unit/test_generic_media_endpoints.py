"""Generic media provider endpoints, safety refusals and silent-drop guards."""

from __future__ import annotations

import base64
import hashlib

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from openai import AsyncOpenAI

from nora.config import Config, ConfigError, load
from nora.config_models import ProviderConfig, provider_for
from nora.domain.media import MediaObject
from nora.domain.owed_readings import OwedReading, Turn
from nora.infra.vision import DESCRIBE_PROMPTS, MediaComprehender, VisionClient
from nora.infra.vision.comprehend import _SHAPE, COMPREHEND_QUESTIONS
from nora.infra.vision.preprocess import VideoCut, VideoWindow
from nora.ingest.comprehension import FINAL_REASONS, MediaComprehension
from nora.obs.metrics import Metrics
from nora.testing.blobs import FakeBlobStore
from nora.testing.fakes import FakeMediaObjectStore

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
            "headers": {"x-tenant": "nora", "User-Agent": "nora-custom/1.0"},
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


@pytest.mark.parametrize("header_name", [
    "Authorization", "Proxy-Authorization", "x-api-key", "api-key",
    "x-goog-api-key", "X-Auth-Token", "Cookie", "X-Custom-Api-Key",
])
def test_provider_config_rejects_credential_headers(header_name):
    with pytest.raises(ValueError, match="credential header"):
        ProviderConfig(
            base_url="https://gw.invalid/v1",
            api_key_env="GW_KEY",
            headers={header_name: "leaked"},
        )
    with pytest.raises(ValueError, match="session_header"):
        ProviderConfig(
            base_url="https://gw.invalid/v1",
            api_key_env="GW_KEY",
            session_header=header_name,
        )


def test_provider_config_rejects_bedrock_media_fields():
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


def test_empty_vision_model_requires_route_model_or_image_model(example_config_path):
    from nora.app.composition_media import (
        _describe_max_bytes,
        _describe_models,
        _describe_providers,
    )
    from nora.subject.config_schema import validate_config

    missing = _base_tree(example_config_path)
    missing["media"]["vision_model"] = ""
    missing["media"]["describe"] = {"image": {"enabled": True, "model": ""}}
    with pytest.raises(ConfigError, match=r"media\.describe"):
        validate_config(missing, base=example_config_path.parent)

    routed = _base_tree(example_config_path)
    routed["media"]["vision_model"] = ""
    routed["media"]["describe"] = {"image": {"enabled": True, "model": "", "max_bytes": 4_000_000}}
    routed["model_routes"] = {"vision": {"provider": "gw", "model": "route-vision"}}
    cfg = Config.model_validate(routed, context={"base": example_config_path.parent})
    assert _describe_models(cfg) == {"image": "route-vision"}
    assert _describe_providers(cfg) == {"image": ""}
    assert _describe_max_bytes(cfg) == {"image": 4_000_000}

    # Minimal config without [media] (custody off, e.g. eval subjects) still loads cleanly.
    omitted = _base_tree(example_config_path)
    omitted.pop("media", None)
    cfg_omitted = Config.model_validate(omitted, context={"base": example_config_path.parent})
    assert _describe_models(cfg_omitted) == {}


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
    assert set(_direct_describer_clients(cfg)) == {"gw"}
    wired = lane(cfg)
    assert wired.model_client_for("vision") is wired.client
    reaction_prov = provider_for(cfg, "reaction")
    assert reaction_prov is not None
    assert reaction_prov.headers == {"x-tenant": "nora", "User-Agent": "nora-custom/1.0"}
    speech_prov = provider_for(cfg, "speech_format")
    assert speech_prov is not None
    assert speech_prov.session_header == "x-req-session"


async def test_configured_headers_including_user_agent_and_session_header_arrive_on_wire(
    example_config_path, monkeypatch,
):
    from nora.app.composition_media import _direct_describer_clients
    from nora.app.raw_clients import _AgentCompletionClient

    seen_headers: list[dict[str, str]] = []

    async def handler(request: web.Request) -> web.Response:
        seen_headers.append({k.lower(): v for k, v in request.headers.items()})
        body = await request.json()
        if body.get("stream"):
            chunk = (
                'data: {"id":"cmpl-1","object":"chat.completion.chunk","created":0,"model":"m",'
                '"choices":[{"index":0,"delta":{"role":"assistant","content":"ok"},"finish_reason":"stop"}]}\n\n'
                "data: [DONE]\n\n"
            )
            return web.Response(text=chunk, content_type="text/event-stream")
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
        prov = provider_for(cfg, "reaction")
        assert prov is not None
        raw = _AgentCompletionClient(
            base_url=str(server.make_url("/v1")), api_key="synthetic-gw",
            model="m", max_tokens=64, temperature=0.0, timeout_seconds=5.0,
            reasoning_effort="low", agent_name="reaction",
            default_headers=prov.headers, session_header=prov.session_header,
        )
        got = await raw.complete(system="s", prompt="u")
        assert got.content == "ok"
        assert len(seen_headers) == 3
        assert all(h.get("x-tenant") == "nora" for h in seen_headers)
        assert all(h.get("user-agent") == "nora-custom/1.0" for h in seen_headers)
        sessions = [h.get("x-req-session", "") for h in seen_headers]
        assert all(s.startswith("ses_") for s in sessions)
        assert len(set(sessions)) == 3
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


@pytest.mark.parametrize("payload", [
    {"error": {"message": "upstream overloaded"}},
    {"error": {"message": "upstream overloaded"}, "choices": []},
    {"id": "cmpl-1", "object": "chat.completion", "created": 0, "model": "m"},
])
async def test_http_200_error_body_or_missing_choices_is_retryable_error_not_refused(payload):
    calls = 0

    async def handler(_request: web.Request) -> web.Response:
        nonlocal calls
        calls += 1
        return web.json_response(payload)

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
        assert res.reason == "error"
        assert calls == 2
    finally:
        await server.close()


_AUTO_AUDIO_PROMPT = f"{COMPREHEND_QUESTIONS['audio']}\n\n{_SHAPE}"
_AUTO_VIDEO_PROMPT = f"{COMPREHEND_QUESTIONS['video']}\n\nAnswer in plain prose, not JSON."


@pytest.mark.parametrize(("media_type", "prompt", "usage", "expect_ok"), [
    # Shipped audio prompts: gateway drops caught; 1-4s real audio accepted.
    ("audio/ogg", DESCRIBE_PROMPTS["audio"], {"prompt_tokens": 43}, False),
    ("audio/ogg", DESCRIBE_PROMPTS["audio"], {"prompt_tokens": 54}, False),
    ("audio/ogg", DESCRIBE_PROMPTS["audio"], {"prompt_tokens": 82}, True),
    ("audio/ogg", DESCRIBE_PROMPTS["audio"], {"prompt_tokens": 169}, True),
    ("audio/ogg", _AUTO_AUDIO_PROMPT, {"prompt_tokens": 156}, False),
    ("audio/ogg", _AUTO_AUDIO_PROMPT, {"prompt_tokens": 188}, True),
    ("audio/ogg", _AUTO_AUDIO_PROMPT, {"prompt_tokens": 240}, True),
    ("audio/ogg", _AUTO_AUDIO_PROMPT, {"prompt_tokens": 272}, True),
    # Shipped video prompts: DeepSeek silent drops (65, 75) caught; 1s silent video accepted.
    ("video/mp4", DESCRIBE_PROMPTS["video"], {"prompt_tokens": 65}, False),
    ("video/mp4", DESCRIBE_PROMPTS["video"], {"prompt_tokens": 75}, False),
    ("video/mp4", DESCRIBE_PROMPTS["video"], {"prompt_tokens": 114}, True),
    ("video/mp4", _AUTO_VIDEO_PROMPT, {"prompt_tokens": 57}, False),
    ("video/mp4", _AUTO_VIDEO_PROMPT, {"prompt_tokens": 127}, True),
    # Explicit modality token breakdown always proves arrival, even when total is low.
    ("audio/ogg", _AUTO_AUDIO_PROMPT, {
        "prompt_tokens": 40, "prompt_tokens_details": {"audio_tokens": 16},
    }, True),
    ("video/mp4", _AUTO_VIDEO_PROMPT, {
        "prompt_tokens": 40, "prompt_tokens_details": {"video_tokens": 30},
    }, True),
    # Endpoint omits usage: cannot prove drop, so accept.
    ("audio/ogg", DESCRIBE_PROMPTS["audio"], None, True),
])
async def test_silent_drop_guard_handles_shipped_prompts_and_short_media(
    media_type, prompt, usage, expect_ok,
):
    calls = 0

    async def handler(_request: web.Request) -> web.Response:
        nonlocal calls
        calls += 1
        body: dict[str, object] = {
            "id": "cmpl-1", "object": "chat.completion", "created": 0, "model": "m",
            "choices": [{
                "index": 0, "finish_reason": "stop",
                "message": {"role": "assistant", "content": "Invented barking dog."},
            }],
        }
        if usage is not None:
            body["usage"] = {
                "completion_tokens": 12,
                "total_tokens": usage["prompt_tokens"] + 12,
                **usage,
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
        res = await client.describe(data=b"synthetic-bytes", media_type=media_type, prompt=prompt)
        assert res.available is expect_ok
        if expect_ok:
            assert res.description == "Invented barking dog."
        else:
            assert res.reason == "media_dropped"
            assert calls == 1
    finally:
        await server.close()


async def test_refused_image_video_and_voice_note_are_final_through_real_read_due():
    """Drive real MediaComprehension.read_due through MediaComprehender and VisionClient so
    refusals on image, video and voice-note summary all end permanently with due_ms=None."""
    assert "refused" in FINAL_REASONS

    async def handler(_request: web.Request) -> web.Response:
        return web.json_response({
            "id": "cmpl-1", "object": "chat.completion", "created": 0, "model": "m",
            "choices": [{
                "index": 0, "finish_reason": "content_filter",
                "message": {"role": "assistant", "content": ""},
            }],
        })

    app = web.Application()
    app.router.add_post("/v1/chat/completions", handler)
    server = TestServer(app)
    await server.start_server()
    try:
        blobs = FakeBlobStore()
        img_sha = await blobs.put(data=RED_PNG)
        vid_bytes = b"synthetic-mp4-bytes"
        vid_sha = await blobs.put(data=vid_bytes)
        voice_sha = hashlib.sha256(b"synthetic-voice-note").hexdigest()
        store = FakeMediaObjectStore(objs=(
            MediaObject(sha256=img_sha, media_type="image/png", size=len(RED_PNG),
                        source="inbound", description="", created_at_ms=1000),
            MediaObject(sha256=vid_sha, media_type="video/mp4", size=len(vid_bytes),
                        source="inbound", description="", created_at_ms=1000),
            MediaObject(sha256=voice_sha, media_type="audio/ogg", size=128,
                        source="inbound", description="", content="hello from voice note",
                        created_at_ms=1000),
        ))
        items = (
            OwedReading(sha256=img_sha, media_type="image/png", size=len(RED_PNG),
                        label="image", platform="signal", conversation_id="g1", content=""),
            OwedReading(sha256=vid_sha, media_type="video/mp4", size=len(vid_bytes),
                        label="video", platform="signal", conversation_id="g1", content=""),
            OwedReading(sha256=voice_sha, media_type="audio/ogg", size=128,
                        label="voice note", platform="signal", conversation_id="g1",
                        content="hello from voice note"),
        )
        put_backs: dict[str, tuple[str, int | None]] = {}

        class _RecordingOwed:
            async def owe(self, **_kw): ...
            async def due_readings(self, **_kw):
                return items
            async def take_turn(self, *, until_ms: int, **_kw):
                return Turn(looks=0, since_ms=1000, until_ms=until_ms)
            async def put_back(self, *, sha256: str, reason: str, due_ms: int | None, **_kw):
                put_backs[sha256] = (reason, due_ms)

        async def _one_window(data: bytes, **_kw) -> VideoCut:
            return VideoCut(
                windows=(VideoWindow(start_seconds=0.0, seconds=2.0, data=data),),
                duration_seconds=2.0, covered_seconds=2.0, capped=False,
            )

        vision = VisionClient(
            client=AsyncOpenAI(base_url=str(server.make_url("/v1")), api_key="k", max_retries=0),
            model="m", max_tokens=256, reasoning_effort="low",
            max_bytes=8 * 1024 * 1024, timeout_seconds=5.0, loop_timeout_seconds=300.0,
        )
        interpreter = MediaComprehender(
            client=vision,
            describe_models={"image": "m", "video": "m", "audio": "m"},
            text_model="m-text",
            cut=_one_window,
        )
        comp = MediaComprehension(
            blobs=blobs, store=store, interpreter=interpreter,
            metrics=Metrics(), spawn=lambda _c: None, owed=_RecordingOwed(),
            clock=lambda: 2.0,
        )
        await comp.read_due()
        assert put_backs == {
            img_sha: ("refused", None),
            vid_sha: ("refused", None),
            voice_sha: ("refused", None),
        }
    finally:
        await server.close()


def test_config_schema_maps_media_provider_errors_to_media_describe(example_config_path):
    from nora.subject.config_schema import validate_config

    data = _base_tree(example_config_path)
    data["media"]["describe"]["video"] = {
        "enabled": True, "model": "v-model", "provider": "omniroute",
    }
    with pytest.raises(ConfigError, match=r"media\.describe"):
        validate_config(data, base=example_config_path.parent)
