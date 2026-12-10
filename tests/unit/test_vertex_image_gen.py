"""Unit tests for `VertexImageGenerator` (`nora.infra.image_gen.vertex_adapter`)."""

from __future__ import annotations

import base64
import json
from pathlib import Path

import httpx
import pytest

from nora.domain.ports import ImageReference, ImageSize
from nora.infra.google.cloud_auth import CLOUD_PLATFORM_SCOPE, GoogleCloudAuthError
from nora.infra.image_gen import build_image_generator
from nora.infra.image_gen.vertex_adapter import VertexImageGenerator

_PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
_JPEG_BYTES = b"\xff\xd8\xff\xe0" + b"\x00" * 32


class _FakeCloudCreds:
    def __init__(
        self,
        *,
        project_id: str = "example-proj",
        bearer: str = "ya29.test",
        err: str = "",
    ) -> None:
        self.project_id = project_id
        self._token = bearer
        self._err = err
        self.scopes: list[str] = []

    async def access_token(self, *, scope: str = CLOUD_PLATFORM_SCOPE) -> str:
        self.scopes.append(scope)
        if self._err:
            raise GoogleCloudAuthError(self._err)
        return self._token


def _ok_body(img_bytes: bytes = _PNG_BYTES, mime: str = "image/png") -> dict[str, object]:
    return {
        "candidates": [
            {
                "finishReason": "STOP",
                "content": {
                    "role": "model",
                    "parts": [
                        {
                            "inlineData": {
                                "mimeType": mime,
                                "data": base64.b64encode(img_bytes).decode("ascii"),
                            }
                        }
                    ],
                },
            }
        ],
        "usageMetadata": {"promptTokenCount": 42, "candidatesTokenCount": 1120},
    }


async def test_t2i_hits_global_vertex_endpoint_and_returns_png():
    seen: list[httpx.Request] = []
    creds = _FakeCloudCreds()

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=_ok_body(_PNG_BYTES, "image/png"))

    gen = VertexImageGenerator(
        credentials=creds,
        model="gemini-3.1-flash-image",
        quality_model="gemini-nano-banana-3",
        location="global",
        transport=httpx.MockTransport(handler),
    )
    res = await gen.generate(prompt="Hong Kong cafe", size=ImageSize(aspect_ratio="16:9"))

    assert res.status == "ok"
    assert res.provider == "vertex"
    assert res.media_type == "image/png"
    assert res.raw == _PNG_BYTES
    assert len(seen) == 1
    assert seen[0].url.host == "aiplatform.googleapis.com"
    assert seen[0].url.path == (
        "/v1/projects/example-proj/locations/global/publishers/google/models/"
        "gemini-3.1-flash-image:generateContent"
    )
    assert seen[0].headers["Authorization"] == "Bearer ya29.test"
    body = json.loads(seen[0].content)
    assert body["generationConfig"]["responseModalities"] == ["IMAGE"]
    assert body["generationConfig"]["imageConfig"] == {"aspectRatio": "16:9"}


async def test_quality_tier_uses_quality_model_and_sniffs_jpeg_bytes():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=_ok_body(_JPEG_BYTES, "image/jpeg"))

    gen = VertexImageGenerator(
        credentials=_FakeCloudCreds(),
        model="gemini-3.1-flash-image",
        quality_model="gemini-nano-banana-3",
        location="us-central1",
        transport=httpx.MockTransport(handler),
    )
    res = await gen.generate(prompt="Night street", quality="quality")

    assert res.status == "ok"
    assert res.media_type == "image/jpeg"
    assert res.raw == _JPEG_BYTES
    assert seen[0].url.host == "us-central1-aiplatform.googleapis.com"
    assert "gemini-nano-banana-3:generateContent" in seen[0].url.path


async def test_multi_reference_images_resolve_via_custody_and_ride_as_inline_data():
    seen: list[httpx.Request] = []
    store = {"abcdef": _PNG_BYTES, "123456": _JPEG_BYTES}

    async def resolver(handle: str) -> bytes | None:
        return store.get(handle)

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=_ok_body())

    gen = VertexImageGenerator(
        credentials=_FakeCloudCreds(),
        transport=httpx.MockTransport(handler),
    )
    res = await gen.generate(
        prompt="Combine Reference 1 and Reference 2",
        reference_images=(
            ImageReference(marker_code="[image abcdef]"),
            ImageReference(marker_code="123456"),
        ),
        reference_resolver=resolver,
    )

    assert res.status == "ok"
    parts = json.loads(seen[0].content)["contents"][0]["parts"]
    assert len(parts) == 3
    assert parts[0]["inlineData"]["mimeType"] == "image/png"
    assert parts[1]["inlineData"]["mimeType"] == "image/jpeg"
    assert parts[2] == {"text": "Combine Reference 1 and Reference 2"}


async def test_missing_reference_fails_closed_without_calling_provider():
    called = False

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200, json=_ok_body())

    async def empty_resolver(_handle: str) -> bytes | None:
        return None

    gen = VertexImageGenerator(
        credentials=_FakeCloudCreds(),
        transport=httpx.MockTransport(handler),
    )
    res = await gen.generate(
        prompt="Edit this",
        reference_images=(ImageReference(marker_code="deadbeef"),),
        reference_resolver=empty_resolver,
    )
    assert res.status == "nothing_found"
    assert res.reason == "unknown_reference"
    assert called is False


async def test_gif_frames_refused_as_no_gif():
    gen = VertexImageGenerator(credentials=_FakeCloudCreds())
    assert gen.max_gif_frames == 0
    res = await gen.generate(prompt="Wave", gif_frames=4)
    assert res.status == "unavailable"
    assert res.reason == "no_gif"


@pytest.mark.parametrize(
    ("http_status", "payload", "expected_status", "expected_reason"),
    [
        (
            429,
            {"error": {"status": "RESOURCE_EXHAUSTED", "message": "Quota exceeded"}},
            "unavailable",
            "quota",
        ),
        (
            429,
            {"error": {"status": "RESOURCE_EXHAUSTED", "message": "Try again later"}},
            "unavailable",
            "rate_limited",
        ),
        (
            403,
            {"error": {"status": "PERMISSION_DENIED", "message": "denied"}},
            "unavailable",
            "auth",
        ),
        (200, {"candidates": [{"finishReason": "IMAGE_SAFETY"}]}, "nothing_found", "refused"),
        (200, {"promptFeedback": {"blockReason": "SAFETY"}}, "nothing_found", "refused"),
        (
            200,
            _ok_body(b"not-an-image", "image/png"),
            "unavailable",
            "bad_response",
        ),
    ],
)
async def test_error_and_refusal_mapping(
    http_status: int,
    payload: dict[str, object],
    expected_status: str,
    expected_reason: str,
):
    gen = VertexImageGenerator(
        credentials=_FakeCloudCreds(),
        transport=httpx.MockTransport(lambda _req: httpx.Response(http_status, json=payload)),
    )
    res = await gen.generate(prompt="Test prompt")
    assert res.status == expected_status
    assert res.reason == expected_reason


async def test_auth_error_maps_to_unavailable_auth():
    gen = VertexImageGenerator(credentials=_FakeCloudCreds(err="auth_rejected"))
    res = await gen.generate(prompt="Test prompt")
    assert res.status == "unavailable"
    assert res.reason == "auth"


def test_factory_builds_vertex_and_degrades_when_credentials_absent():
    assert build_image_generator(provider="vertex") is None
    built = build_image_generator(
        provider="vertex",
        cloud_credentials=_FakeCloudCreds(),
        model="gemini-3.1-flash-image",
        quality_model="gemini-nano-banana-3",
        max_reference_images=6,
    )
    assert isinstance(built, VertexImageGenerator)
    assert built.max_reference_images == 6
    assert built.max_gif_frames == 0


def test_composition_wiring_builds_vertex_lane_and_degrades_cleanly(tmp_path: Path):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    from nora.app.composition_media import _image_gen_wiring
    from nora.config import load as load_config
    from nora.obs.metrics import Metrics

    cfg_path = tmp_path / "config.toml"
    base_cfg = Path(__file__).resolve().parents[2] / "config.example.toml"
    text = base_cfg.read_text(encoding="utf-8")
    text = text.replace(
        '[image_gen]\nenabled = false\nprovider = "xai"',
        '[image_gen]\nenabled = true\nprovider = "vertex"',
    )
    cfg_path.write_text(text, encoding="utf-8")
    (tmp_path / "identity.toml").write_text("", encoding="utf-8")
    (tmp_path / "policy.toml").write_text("", encoding="utf-8")
    cfg = load_config(cfg_path, require_secrets=False)

    # Missing credential env -> degrades to None, never raises.
    gen_missing, keeper = _image_gen_wiring(cfg, Metrics(), {}, state_dir=tmp_path)
    assert gen_missing is None
    assert keeper is None

    # Valid SA JSON -> builds VertexImageGenerator.
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")
    sa = json.dumps({
        "type": "service_account",
        "project_id": "example-proj",
        "client_email": "nora-cloud@example.org",
        "private_key": pem,
    })
    gen_ok, keeper_ok = _image_gen_wiring(
        cfg, Metrics(), {"GOOGLE_CLOUD_SERVICE_ACCOUNT_JSON": sa}, state_dir=tmp_path,
    )
    assert isinstance(gen_ok, VertexImageGenerator)
    assert keeper_ok is None
