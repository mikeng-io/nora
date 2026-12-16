"""Unit tests for `VertexTtsSpeaker` (`nora.infra.tts_vertex`) and voice wiring."""

from __future__ import annotations

import base64
import io
import json
import wave
from pathlib import Path

import httpx
import pytest

from nora.domain.ports import SpeakResult
from nora.infra.google.cloud_auth import CLOUD_PLATFORM_SCOPE, GoogleCloudAuthError
from nora.infra.tts_vertex import VertexTtsSpeaker


class _FakeCloudCreds:
    def __init__(
        self,
        *,
        project_id: str = "example-proj",
        bearer: str = "ya29.tts",
        err: str = "",
    ) -> None:
        self.project_id = project_id
        self._bearer = bearer
        self._err = err

    async def access_token(self, *, scope: str = CLOUD_PLATFORM_SCOPE) -> str:
        if self._err:
            raise GoogleCloudAuthError(self._err)
        return self._bearer


def _wav_bytes() -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(24000)
        wf.writeframes(b"\x00\x01" * 16)
    return buf.getvalue()


def _ok_payload(audio: bytes, mime: str = "audio/wav") -> dict[str, object]:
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
                                "data": base64.b64encode(audio).decode("ascii"),
                            }
                        }
                    ],
                },
            }
        ]
    }


async def test_synthesizes_pure_text_to_wav_with_aoede_and_yue_hk():
    wav = _wav_bytes()
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=_ok_payload(wav, "audio/wav"))

    speaker = VertexTtsSpeaker(
        credentials=_FakeCloudCreds(),
        transport=httpx.MockTransport(handler),
    )
    res = await speaker.speak(text="喂，我係 Nora 呀！")

    assert res == SpeakResult(available=True, audio=wav, media_type="audio/wav")
    assert len(seen) == 1
    assert seen[0].url.host == "aiplatform.googleapis.com"
    assert seen[0].url.path == (
        "/v1/projects/example-proj/locations/global/publishers/google/models/"
        "gemini-3.8-flash-tts:generateContent"
    )
    assert seen[0].headers["Authorization"] == "Bearer ya29.tts"
    body = json.loads(seen[0].content)
    assert "systemInstruction" not in body
    assert body["contents"] == [{"role": "user", "parts": [{"text": "喂，我係 Nora 呀！"}]}]
    assert body["generationConfig"] == {
        "responseModalities": ["AUDIO"],
        "speechConfig": {
            "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": "Aoede"}},
            "languageCode": "yue-HK",
        },
    }


async def test_per_call_voice_override_and_pcm_wrapping_to_wav():
    pcm = b"\x01\x02" * 32
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=_ok_payload(pcm, "audio/L16;codec=pcm;rate=24000"))

    speaker = VertexTtsSpeaker(
        credentials=_FakeCloudCreds(),
        voice="Aoede",
        model="gemini-2.5-flash-tts",
        transport=httpx.MockTransport(handler),
    )
    res = await speaker.speak(text="唔該晒", voice="Kore")

    assert res.available is True
    assert res.media_type == "audio/wav"
    with wave.open(io.BytesIO(res.audio), "rb") as wf:
        assert wf.getnchannels() == 1
        assert wf.getsampwidth() == 2
        assert wf.getframerate() == 24000
        assert wf.getnframes() == len(pcm) // 2
        assert wf.readframes(wf.getnframes()) == pcm
    body = json.loads(seen[0].content)
    assert body["generationConfig"]["speechConfig"]["voiceConfig"]["prebuiltVoiceConfig"] == {
        "voiceName": "Kore",
    }


@pytest.mark.parametrize(
    ("raw_bytes", "mime"),
    [
        (b"not-a-wav-container", "audio/wav"),
        (b"RIFF\x10\x00\x00\x00WAVEfmt truncated", "audio/wav"),
        (b"\x01\x02\x03", "audio/L16;codec=pcm;rate=24000"),
        (b"\x01\x02" * 8, "audio/L16;codec=pcm;rate=0"),
        (b"\x01\x02" * 8, "audio/L16;codec=pcm;rate=999999"),
        (b"OggS\x00\x02fake", "audio/ogg"),
    ],
)
async def test_malformed_audio_payloads_return_unavailable_never_raise(raw_bytes: bytes, mime: str):
    def handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_ok_payload(raw_bytes, mime))

    speaker = VertexTtsSpeaker(
        credentials=_FakeCloudCreds(),
        transport=httpx.MockTransport(handler),
    )
    res = await speaker.speak(text="測試")
    assert res == SpeakResult(available=False, reason="error")


async def test_pcm_boundary_that_exceeds_wav_cap_after_header_returns_error():
    # 8 MiB - 42 bytes of raw PCM wraps to 8 MiB + 2 bytes with the 44-byte WAV header.
    near_cap_pcm = b"\x00\x01" * ((8 * 1024 * 1024 - 42) // 2)
    speaker = VertexTtsSpeaker(
        credentials=_FakeCloudCreds(),
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(200, json=_ok_payload(near_cap_pcm, "audio/L16;rate=24000")),
        ),
    )
    res = await speaker.speak(text="邊界測試")
    assert res == SpeakResult(available=False, reason="error")


async def test_empty_text_short_circuits_without_calling_provider():
    called = False

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200, json=_ok_payload(_wav_bytes()))

    speaker = VertexTtsSpeaker(
        credentials=_FakeCloudCreds(),
        transport=httpx.MockTransport(handler),
    )
    res = await speaker.speak(text="   \n\t ")
    assert res == SpeakResult(available=False, reason="empty")
    assert called is False


async def test_timeout_auth_and_http_errors_degrade_never_raise():
    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    s_timeout = VertexTtsSpeaker(
        credentials=_FakeCloudCreds(),
        transport=httpx.MockTransport(timeout_handler),
    )
    assert (await s_timeout.speak(text="喂")).reason == "timeout"

    s_auth = VertexTtsSpeaker(credentials=_FakeCloudCreds(err="auth_rejected"))
    assert (await s_auth.speak(text="喂")).reason == "error"

    s_403 = VertexTtsSpeaker(
        credentials=_FakeCloudCreds(),
        transport=httpx.MockTransport(lambda _r: httpx.Response(403, json={"error": {}})),
    )
    assert (await s_403.speak(text="喂")).reason == "error"

    s_empty = VertexTtsSpeaker(
        credentials=_FakeCloudCreds(),
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={"candidates": []})),
    )
    assert (await s_empty.speak(text="喂")) == SpeakResult(available=False, reason="empty")


def test_voice_wire_builds_vertex_speaker_with_aoede_default_and_degrades(
    tmp_path: Path, example_config_path: Path,
):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    from nora.config import load as load_config
    from nora.obs.metrics import Metrics
    from nora.voice.wire import _NormaliseOnly
    from nora.voice.wire import speaker as wire_speaker

    cfg_path = tmp_path / "config.toml"
    text = example_config_path.read_text(encoding="utf-8")
    text = text.replace(
        '[speech.tts]\nenabled = false\nprovider = ""',
        '[speech.tts]\nenabled = true\nprovider = "vertex"',
    ).replace(
        '[speech.tts.format]\nmode = "off"',
        '[speech.tts.format]\nmode = "model"',
    )
    cfg_path.write_text(text, encoding="utf-8")
    (tmp_path / "identity.toml").write_text("", encoding="utf-8")
    (tmp_path / "policy.toml").write_text("", encoding="utf-8")

    # Missing SA credential -> degrades to None, never raises.
    cfg_missing = load_config(cfg_path, require_secrets=False)
    cfg_missing._credentials = {}
    assert wire_speaker(cfg_missing, None, Metrics()).speaker is None

    # Invalid UTF-8 credential file -> degrades cleanly, never aborts startup.
    bad_file = tmp_path / "corrupt-key.json"
    bad_file.write_bytes(b"\xff\xfe\x00\x80")
    cfg_bad = load_config(cfg_path, require_secrets=False)
    cfg_bad._credentials = {"GOOGLE_CLOUD_SERVICE_ACCOUNT_JSON": str(bad_file)}
    assert wire_speaker(cfg_bad, None, Metrics()).speaker is None

    # Valid SA file path -> VertexTtsSpeaker with Aoede default and _NormaliseOnly.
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
    cfg_ok = load_config(cfg_path, require_secrets=False)
    cfg_ok._credentials = {"GOOGLE_CLOUD_SERVICE_ACCOUNT_JSON": str(sa_file)}
    built = wire_speaker(cfg_ok, None, Metrics()).speaker
    assert isinstance(built, VertexTtsSpeaker)
    assert built._voice == "Aoede"
    assert isinstance(built._formatter, _NormaliseOnly)
