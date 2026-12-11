"""Unit tests for `VertexImageGenerator` (`nora.infra.image_gen.vertex_adapter`)."""

from __future__ import annotations

import base64
import io
import json
import logging
from pathlib import Path

import httpx
import pytest
from PIL import Image

from nora.domain.ports import ImageReference, ImageSize
from nora.infra.google.cloud_auth import CLOUD_PLATFORM_SCOPE, GoogleCloudAuthError
from nora.infra.image_gen import build_image_generator
from nora.infra.image_gen.vertex_adapter import VertexImageGenerator


def _make_image(fmt: str, *, exif_software: str | None = None) -> bytes:
    img = Image.new("RGB", (8, 8), color=(40, 120, 200))
    buf = io.BytesIO()
    if exif_software is not None and fmt == "JPEG":
        exif = img.getexif()
        exif[0x0131] = exif_software
        img.save(buf, format="JPEG", exif=exif.tobytes())
    else:
        img.save(buf, format=fmt)
    return buf.getvalue()


_PNG_BYTES = _make_image("PNG")
_JPEG_BYTES = _make_image("JPEG")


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
    assert body["generationConfig"]["imageConfig"] == {
        "imageSize": "1K",
        "aspectRatio": "16:9",
    }


@pytest.mark.parametrize(
    ("tier", "expected_size"),
    [("small", "1K"), ("medium", "1K"), ("large", "2K")],
)
async def test_image_size_tier_maps_to_vertex_image_size(tier: str, expected_size: str):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=_ok_body())

    gen = VertexImageGenerator(
        credentials=_FakeCloudCreds(),
        transport=httpx.MockTransport(handler),
    )
    res = await gen.generate(
        prompt="City skyline",
        size=ImageSize(tier=tier, aspect_ratio="3:2"),  # type: ignore[arg-type]
    )
    assert res.status == "ok"
    body = json.loads(seen[0].content)
    assert body["generationConfig"]["imageConfig"] == {
        "imageSize": expected_size,
        "aspectRatio": "3:2",
    }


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


def test_composition_wiring_builds_vertex_lane_and_degrades_cleanly(
    tmp_path: Path, example_config_path: Path,
):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    from nora.app.composition_media import _image_gen_wiring
    from nora.config import load as load_config
    from nora.obs.metrics import Metrics

    cfg_path = tmp_path / "config.toml"
    text = example_config_path.read_text(encoding="utf-8")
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

    # Invalid UTF-8 credential file -> degrades cleanly, never aborts startup.
    bad_file = tmp_path / "corrupt-key.json"
    bad_file.write_bytes(b"\xff\xfe\x00\x80")
    gen_bad, _ = _image_gen_wiring(
        cfg, Metrics(), {"GOOGLE_CLOUD_SERVICE_ACCOUNT_JSON": str(bad_file)}, state_dir=tmp_path,
    )
    assert gen_bad is None

    # Valid SA file path -> builds VertexImageGenerator.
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
    sa_file = tmp_path / "sa.json"
    sa_file.write_text(sa, encoding="utf-8")
    gen_ok, keeper_ok = _image_gen_wiring(
        cfg, Metrics(), {"GOOGLE_CLOUD_SERVICE_ACCOUNT_JSON": str(sa_file)}, state_dir=tmp_path,
    )
    assert isinstance(gen_ok, VertexImageGenerator)
    assert keeper_ok is None


async def test_reference_exif_is_stripped_before_upload_and_custody_stays_intact():
    gps_marker = "CameraGPS-22.3193N"
    raw_with_exif = _make_image("JPEG", exif_software=gps_marker)
    assert gps_marker.encode() in raw_with_exif
    seen: list[httpx.Request] = []

    async def resolver(_handle: str) -> bytes | None:
        return raw_with_exif

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=_ok_body())

    gen = VertexImageGenerator(
        credentials=_FakeCloudCreds(),
        transport=httpx.MockTransport(handler),
    )
    res = await gen.generate(
        prompt="Keep face",
        reference_images=(ImageReference(marker_code="abcdef"),),
        reference_resolver=resolver,
    )
    assert res.status == "ok"
    uploaded_b64 = json.loads(seen[0].content)["contents"][0]["parts"][0]["inlineData"]["data"]
    uploaded = base64.b64decode(uploaded_b64)
    assert gps_marker.encode() not in uploaded
    with Image.open(io.BytesIO(uploaded)) as img:
        assert not img.getexif()
    # Custody bytes untouched.
    assert gps_marker.encode() in raw_with_exif


async def test_non_image_reference_is_rejected_before_any_http_call():
    called = False

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200, json=_ok_body())

    async def pdf_resolver(_handle: str) -> bytes | None:
        return b"%PDF-1.7 confidential document bytes"

    gen = VertexImageGenerator(
        credentials=_FakeCloudCreds(),
        transport=httpx.MockTransport(handler),
    )
    res = await gen.generate(
        prompt="Draw",
        reference_images=(ImageReference(marker_code="abcdef"),),
        reference_resolver=pdf_resolver,
    )
    assert res.status == "unavailable"
    assert res.reason == "reference_invalid"
    assert called is False


async def test_reference_resolver_exception_maps_to_unavailable_not_nothing_found():
    async def broken_resolver(_handle: str) -> bytes | None:
        raise RuntimeError("blob store unreachable")

    gen = VertexImageGenerator(credentials=_FakeCloudCreds())
    res = await gen.generate(
        prompt="Draw",
        reference_images=(ImageReference(marker_code="abcdef"),),
        reference_resolver=broken_resolver,
    )
    assert res.status == "unavailable"
    assert res.reason == "reference_error"


async def test_org_policy_403_maps_to_unavailable_auth_and_error_text_not_logged(caplog):
    echo_marker = "PROMPT_ECHO_SENTINEL_999"

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            403,
            json={
                "error": {
                    "status": "PERMISSION_DENIED",
                    "message": "Request denied by organization policy",
                }
            },
        )

    gen = VertexImageGenerator(
        credentials=_FakeCloudCreds(),
        transport=httpx.MockTransport(handler),
    )
    res = await gen.generate(prompt="Test")
    assert res.status == "unavailable"
    assert res.reason == "auth"

    def bad_req_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            json={"error": {"status": "INVALID_ARGUMENT", "message": echo_marker}},
        )

    gen_bad = VertexImageGenerator(
        credentials=_FakeCloudCreds(),
        transport=httpx.MockTransport(bad_req_handler),
    )
    with caplog.at_level(logging.WARNING, logger="nora.image_gen.vertex"):
        res_bad = await gen_bad.generate(prompt="Test")
    assert res_bad.status == "unavailable"
    assert res_bad.reason == "bad_request"
    assert echo_marker not in caplog.text


async def test_decompression_bomb_reference_rejected_before_http_call():
    # A highly compressible 5000x5000 solid PNG (~100 KB compressed, >12 MP ceiling).
    buf = io.BytesIO()
    Image.new("RGBA", (5000, 5000), color=(0, 0, 0, 255)).save(buf, format="PNG")
    bomb = buf.getvalue()
    assert len(bomb) < 512 * 1024

    called = False

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200, json=_ok_body())

    async def resolver(_handle: str) -> bytes | None:
        return bomb

    gen = VertexImageGenerator(
        credentials=_FakeCloudCreds(),
        transport=httpx.MockTransport(handler),
    )
    res = await gen.generate(
        prompt="Edit",
        reference_images=(ImageReference(marker_code="abcdef"),),
        reference_resolver=resolver,
    )
    assert res.status == "unavailable"
    assert res.reason == "reference_too_large"
    assert called is False


async def test_large_rotated_reference_downscales_and_applies_exif_orientation():
    img = Image.new("RGB", (3000, 2000), color=(20, 80, 160))
    exif = img.getexif()
    exif[0x0112] = 6  # Rotate 90 degrees clockwise -> height > width after transpose.
    buf = io.BytesIO()
    img.save(buf, format="JPEG", exif=exif.tobytes())
    raw = buf.getvalue()
    seen: list[httpx.Request] = []

    async def resolver(_handle: str) -> bytes | None:
        return raw

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=_ok_body())

    gen = VertexImageGenerator(
        credentials=_FakeCloudCreds(),
        transport=httpx.MockTransport(handler),
    )
    res = await gen.generate(
        prompt="Keep pose",
        reference_images=(ImageReference(marker_code="abcdef"),),
        reference_resolver=resolver,
    )
    assert res.status == "ok"
    uploaded_b64 = json.loads(seen[0].content)["contents"][0]["parts"][0]["inlineData"]["data"]
    with Image.open(io.BytesIO(base64.b64decode(uploaded_b64))) as out:
        assert max(out.size) <= 2048
        assert out.height > out.width
        assert not out.getexif()


async def test_palette_transparency_preserved_and_animated_reference_rejected():
    # Palette ('P') PNG with index 0 marked transparent.
    pal = Image.new("P", (4, 4), color=0)
    pal.putpalette([0, 0, 0, 255, 0, 0] + [0] * (254 * 3))
    pal.putpixel((2, 2), 1)
    pal_buf = io.BytesIO()
    pal.save(pal_buf, format="PNG", transparency=0)
    seen: list[httpx.Request] = []

    async def pal_resolver(_handle: str) -> bytes | None:
        return pal_buf.getvalue()

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=_ok_body())

    gen = VertexImageGenerator(
        credentials=_FakeCloudCreds(),
        transport=httpx.MockTransport(handler),
    )
    res = await gen.generate(
        prompt="Sticker edit",
        reference_images=(ImageReference(marker_code="abcdef"),),
        reference_resolver=pal_resolver,
    )
    assert res.status == "ok"
    part = json.loads(seen[0].content)["contents"][0]["parts"][0]["inlineData"]
    assert part["mimeType"] == "image/png"
    with Image.open(io.BytesIO(base64.b64decode(part["data"]))) as out:
        assert out.mode == "RGBA"
        assert out.getpixel((0, 0))[3] == 0
        assert out.getpixel((2, 2))[3] == 255

    # Animated PNG (2 frames) must fail closed before HTTP.
    anim_buf = io.BytesIO()
    f1 = Image.new("RGBA", (4, 4), color=(10, 20, 30, 255))
    f2 = Image.new("RGBA", (4, 4), color=(40, 50, 60, 255))
    f1.save(anim_buf, format="PNG", save_all=True, append_images=[f2], duration=100)
    called_anim = False

    def anim_handler(_request: httpx.Request) -> httpx.Response:
        nonlocal called_anim
        called_anim = True
        return httpx.Response(200, json=_ok_body())

    async def anim_resolver(_handle: str) -> bytes | None:
        return anim_buf.getvalue()

    gen_anim = VertexImageGenerator(
        credentials=_FakeCloudCreds(),
        transport=httpx.MockTransport(anim_handler),
    )
    res_anim = await gen_anim.generate(
        prompt="Still edit",
        reference_images=(ImageReference(marker_code="abcdef"),),
        reference_resolver=anim_resolver,
    )
    assert res_anim.status == "unavailable"
    assert res_anim.reason == "reference_invalid"
    assert called_anim is False
