"""Speech transcription, synthesis, voice-controller, and wake-detection configuration models."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from nora.config.google_cloud import VertexTtsConfig


class SpeechQwenConfig(BaseModel):
    """Local Qwen runtime device, independent of either role's model choice."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    device: Literal["cpu", "vulkan"] = "cpu"


class SpeechSttConfig(BaseModel):
    """Transcribe voice notes through the local OpenAI-compatible endpoint. Speech
    needs a transcript independently of media descriptions."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    endpoint: str = "http://stt:8000"
    model: str = "noise-detection"
    qwen: SpeechQwenConfig = SpeechQwenConfig()
    language: str = "yue"
    timeout_seconds: float = Field(default=30.0, gt=0)


class SpeechEntryConfigBase(BaseModel):
    """Shared config for one `[speech.tts] sidecars` entry; see `SidecarEntry`."""

    model_config = ConfigDict(extra="forbid")


class SidecarEntry(SpeechEntryConfigBase):
    """Map a bare guild ID to the controller that owns its voice connection."""

    guild: str
    endpoint: str

    @field_validator("guild")
    @classmethod
    def _bare_guild_id(cls, value: str) -> str:
        value = value.strip()
        if not value or "/" in value:
            raise ValueError(
                f"sidecars entry guild {value!r} must be a bare Discord guild "
                "id, not \"<guild_id>/<channel_id>\" — an entry maps a GUILD "
                "to the audio-controller that owns its voice connection "
                "(docs/design/voice/). Where a guild's SPEECH is "
                "recorded is policy.toml's `voice = true`, not here."
            )
        return value

    @field_validator("endpoint")
    @classmethod
    def _non_empty_base(cls, value: str) -> str:
        # STRIPPED, not merely checked: composition passes the value to the client
        # as loaded, so a padded " http://voice-sidecar:4600" would load clean and
        # die at the first request with a URL error instead of at load.
        value = value.strip()
        if not value:
            raise ValueError(
                "a sidecars entry has an empty endpoint. An entry with no "
                "controller behind it would admit a join the hub then cannot "
                "make — leave the guild out to mean 'no voice here', which "
                "fails closed."
            )
        return value


class SpeechTtsFormatConfig(BaseModel):
    """Fit a spoken reply to the synthesis provider's input constraints."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    # A model rewrite is spoken only when a code check finds every letter and digit
    # of her reply unchanged and in order.
    mode: Literal["off", "normalise", "model"] = "off"
    # The formatter's independently configured model alias.
    model: str = "nora-gate"
    reasoning_effort: Literal[
        "", "none", "minimal", "low", "medium", "high", "xhigh", "max"
    ] = "none"
    timeout_seconds: float = Field(default=2.0, gt=0, le=10)
    max_tokens: int = Field(default=1024, ge=64)
    min_chars: int = Field(default=12, ge=0)
    max_chars: int = Field(default=200, ge=1)

    @model_validator(mode="after")
    def _bounds_are_ordered(self) -> SpeechTtsFormatConfig:
        if self.min_chars > self.max_chars:
            raise ValueError(
                "[speech.tts.format] min_chars is above max_chars, so no reply "
                "would ever be formatted"
            )
        return self


class SpeechTtsConfig(BaseModel):
    """Optional voice-channel synthesis through the configured provider."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    provider: str = ""
    voice: str = ""
    api_key_env: str = "MINIMAX_CN_API_KEY"
    # MiniMax uses 1.0 for natural speed and source volume. Pitch is in semitones.
    speed: float = Field(default=1.0, ge=0.5, le=2.0)
    # `pitch` is the one INTEGER knob in voice_setting (MiniMax schema: `type: integer` in
    # [-12, 12]); a float default would change the wire from `0` to `0.0`.
    pitch: int = Field(default=0, ge=-12, le=12)
    vol: float = Field(default=1.0, ge=0.1, le=10.0)
    # Omit an empty emotion so the provider chooses its default. speech-2.8-turbo does
    # not support `whisper`, so it is not accepted.
    emotion: Literal["", "happy", "sad", "angry", "fearful", "disgusted",
                     "surprised", "calm", "fluent"] = ""
    # `voice_setting.text_normalization`: the vendor's Chinese/English normalization, said
    # to improve digit reading at a small latency cost. Off by default, the vendor's default.
    text_normalization: bool = False
    # MiniMax applies original/replacement pairs to every request. Validate at startup
    # to avoid mid-turn rejection.
    pronunciation: list[str] = Field(default_factory=list)
    # The speech formatter: see SpeechTtsFormatConfig.
    format: SpeechTtsFormatConfig = SpeechTtsFormatConfig()
    # Vertex AI Gemini-TTS settings when provider = "vertex".
    vertex: VertexTtsConfig = VertexTtsConfig()
    # Per-guild controller routing, and the join allow-list: empty leaves the voice seam unwired.
    sidecars: list[SidecarEntry] = Field(default_factory=list)
    # What the controllers know the process that owns their connections by.
    controller_credential_env: str = "VOICE_CONTROLLER_CREDENTIAL"

    @property
    def sidecars_by_guild(self) -> dict[str, str]:
        """`{guild_id: endpoint}`, the shape every consumer wants, built from the list the parity
        gate needs. Duplicate guilds are refused at load, so this never silently drops one."""
        return {entry.guild: entry.endpoint for entry in self.sidecars}

    @field_validator("pronunciation")
    @classmethod
    def _pronunciation_entries_are_pairs(cls, value: list[str]) -> list[str]:
        """MiniMax requires one slash with nonempty text on both sides."""
        for entry in value:
            original, sep, replacement = entry.partition("/")
            if not sep or not original.strip() or not replacement.strip() or "/" in replacement:
                raise ValueError(
                    f"[speech.tts] pronunciation entry {entry!r} is not "
                    "'original/replacement' (one slash, both sides non-empty)"
                )
        return value

    @model_validator(mode="after")
    def _no_guild_is_listed_twice(self) -> SpeechTtsConfig:
        """A guild can have only one voice controller."""
        seen: set[str] = set()
        for entry in self.sidecars:
            if entry.guild in seen:
                raise ValueError(
                    f"[speech.tts] sidecars lists guild {entry.guild!r} twice — "
                    "one guild has exactly one audio-controller "
                    "(docs/design/voice/)"
                )
            seen.add(entry.guild)
        return self


class SpeechWakeConfig(BaseModel):
    """Wake detection settings shared with the standalone voice wake container. It loads
    them once at boot, so a change needs a voice-wake restart."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    threshold: float = Field(default=0.5, ge=0, le=1)
    model_path: str = "/app/models/喂Nora.onnx"
    stt_model: str = "sensevoice"
    # Silero detects the end of speech in 80 ms chunks when VAD is enabled.
    vad_enabled: bool = True
    vad_threshold: float = Field(default=0.5, ge=0, le=1)
    silence_tail_ms: int = Field(default=800, gt=0)
    max_utterance_s: float = Field(default=10.0, gt=0)
    silence_rms: float = Field(default=400.0, ge=0)


class SpeechConfig(BaseModel):
    """Configure local transcription and cloud synthesis independently."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    stt: SpeechSttConfig = SpeechSttConfig()
    tts: SpeechTtsConfig = SpeechTtsConfig()
    wake: SpeechWakeConfig = SpeechWakeConfig()
