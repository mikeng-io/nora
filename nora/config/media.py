"""Media custody, recognition, describer, image/video generation, and music configuration models."""

from __future__ import annotations

from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from nora.config.google_cloud import VertexImageGenConfig


class RecognitionConfig(BaseModel):
    """The face recogniser service. While it is off nobody is learned or named."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    # `asked`: only whoever said yes is recognised. `included`: every member who has not said no.
    members: Literal["asked", "included"] = "asked"
    # Also names, never learns, whoever is sure in pictures sent in group rooms not open to anyone.
    group_pictures: bool = False
    url: str = "http://face-recogniser:8000"
    # The service's own limit is 10 s per picture, waiting for a slot included.
    timeout_seconds: float = Field(default=15.0, gt=0)

    @model_validator(mode="after")
    def _matches_on_this_machine(self) -> RecognitionConfig:
        """Faces are matched on this machine: only the compose service or loopback may do it."""
        if self.enabled and urlsplit(self.url).hostname not in (
                "face-recogniser", "localhost", "127.0.0.1", "::1"):
            raise ValueError("[media.recognition] url must be on this machine")
        return self


class DescriberConfig(BaseModel):
    """Separate opt-in from model choice. An enabled modality without a usable model
    must report unavailable rather than silently changing providers."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    model: str = ""
    # Empty inherits `[model_routes.vision]` (or `[llm]`); otherwise names `[providers.<name>]`.
    provider: str = ""
    # Zero inherits the shared byte ceiling; video can need a larger request than stills.
    max_bytes: int = 0


class VideoDescriberConfig(DescriberConfig):
    # Only video chunks; at the chunk cap, provenance and description record truncation.
    chunk_seconds: int = 30
    chunk_max: int = 30


class DescribersConfig(BaseModel):
    """Configure interpretation by modality. Audio and video require explicit enablement."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    image: DescriberConfig = DescriberConfig(enabled=True)
    audio: DescriberConfig = DescriberConfig()
    video: VideoDescriberConfig = VideoDescriberConfig()


class RustfsBlobConfig(BaseModel):
    """S3 encrypted-blob storage. With `region`, AWS's own store signed in to as this process's
    role, or no start; with `endpoint`, another one by key, or the filesystem."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    endpoint: str = ""
    region: str = ""
    bucket: str = "nora-media"
    access_key_env: str = "RUSTFS_ROOT_USER"
    secret_key_env: str = "RUSTFS_ROOT_PASSWORD"  # noqa: S105 — names an env var, not a secret

    @model_validator(mode="after")
    def _region_says_the_whole_store(self) -> RustfsBlobConfig:
        """A region half set would leave files on a disk that may not last."""
        if self.region and not self.enabled:
            raise ValueError("[media.rustfs] region is set without enabled = true")
        # Bucket names are shared by all of AWS, so the default is somebody else's.
        if self.region and not (self.bucket and "bucket" in self.model_fields_set):
            raise ValueError("[media.rustfs] region is set without bucket")
        if self.region and self.endpoint:
            raise ValueError("[media.rustfs] region and endpoint name two stores: set one")
        if self.region and ":" in self.bucket:  # an ARN brings a host and a region of its own
            raise ValueError("[media.rustfs] bucket must be a bucket's name, not an ARN")
        return self


class MediaConfig(BaseModel):
    """Optional attachment custody settings. Storage and model input have independent budgets."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    # No media path key: a record row and its blob are one custody boundary under data_dir.
    enabled: bool = True
    # Names the env var holding the base64-encoded 32-byte AES-256 key. Empty
    # means no key configured, which — like `enabled = false` — is custody OFF. A
    # malformed key degrades to OFF too: never plaintext, never a startup crash.
    encryption_key_env: str = ""
    # Encryption applies to both local and object storage.
    rustfs: RustfsBlobConfig = RustfsBlobConfig()
    # Signal's own attachment ceiling. A refusal is a policy outcome with its
    # own metric label, never a crash and never a truncated blob.
    max_bytes: int = 100 * 1024 * 1024
    # Short, because this runs on the ingest path the SSE reader awaits — the
    # same argument `SignalRoster`'s 4 s makes against `directory`'s 10 s.
    timeout_seconds: float = 8.0

    # Reading an image through a model is separate from retaining its bytes.
    vision_model: str = ""
    # Generous, because reasoning shares the output budget and transcribing a
    # busy screenshot is long — capped so one description cannot eat a turn.
    vision_max_tokens: int = 1024
    vision_reasoning_effort: str = "low"
    # A blob safe to store may be too large for a model request; 8 MiB is a ~10.7 MiB body.
    vision_max_bytes: int = 8 * 1024 * 1024
    # Cap each request within the loop budget: the ceiling is
    # min(this, llm.timeout_seconds * 0.6 / waves).
    vision_timeout_seconds: float = 20.0
    # Keep vision_model as an alias for the image model only.
    describe: DescribersConfig = DescribersConfig()

    small_copies: bool = False  # Off, those made are still deleted with their originals.
    # Sticker interpretation costs model calls. Off, bytes fetched before are kept and reused.
    sticker_descriptions: bool = False
    # One comprehension read per medium, shared; off, custody still records a voice note's words.
    comprehension: bool = True
    comprehension_text_model: str = ""
    # Bound transcript descriptions without truncating stored comprehension. Voice
    # notes retain the spoken words.
    comprehension_render_chars: int = 240
    # Fall back to bare handles on timeout so media lookup cannot stall rendering.
    join_timeout_seconds: float = 3.0
    # Concurrent reads multiply both buffered bytes and model quota usage.
    comprehension_max_concurrent: int = 4
    recognition: RecognitionConfig = RecognitionConfig()

    @model_validator(mode="after")
    def _a_region_keeps_files(self) -> MediaConfig:
        """The region says that files are held; with custody off none would be."""
        if self.rustfs.region and not self.enabled:
            raise ValueError("[media.rustfs] region is set while [media] enabled = false")
        return self

    def describer_for(self, modality: str) -> DescriberConfig | None:
        """Resolve a supported modality, preferring an explicit image key over the
        vision_model alias. Return None for unknown modalities: the caller's cue to
        answer unavailable, never nothing_found."""
        # Restrict lookup to declared fields because model attributes also include methods.
        if modality not in DescribersConfig.model_fields:
            return None
        describer: DescriberConfig | None = getattr(self.describe, modality, None)
        if describer is None:
            return None
        if modality == "image" and not describer.model:
            return describer.model_copy(update={"model": self.vision_model})
        return describer



class XaiImageGenConfig(BaseModel):
    """xAI generation models and provider authentication."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    issuer_url: str = "https://auth.x.ai"
    base_url: str = "https://api.x.ai"
    model: str = "grok-imagine-image"
    quality_model: str = "grok-imagine-image-quality"
    timeout_seconds: float = 90.0
    refresh_token_env: str = "XAI_OAUTH_REFRESH_TOKEN"  # noqa: S105 — names an env var, not a secret
    # xAI accepts at most five references. An override may only reduce that limit.
    max_reference_images: int | None = Field(default=None, ge=1, le=5)
    keepalive: bool = True
    refresh_interval_hours: float = Field(default=24.0, ge=1, le=72)


_GptImageQuality = Literal["low", "medium", "high", "xhigh", "max", "auto"]


class _GptImageLaneConfig(BaseModel):
    """Every GPT Image lane's knobs; the qualities map `"standard"` / `"quality"`."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    model: str = Field(default="gpt-image-2.6-flare", min_length=1)
    standard_quality: _GptImageQuality = "medium"
    high_quality: _GptImageQuality = "high"
    timeout_seconds: float = Field(default=180.0, gt=0)
    #: References per call; unset is `GPT_IMAGE_MAX_REFERENCE_IMAGES`, a value only lowers it.
    max_reference_images: int | None = Field(default=None, ge=1, le=16)
    #: Most GIF frames (the API takes 2..16); 0 makes stills only (a model before gpt-image-2.6).
    max_gif_frames: Literal[0] | Annotated[int, Field(ge=2, le=16)] = 0


class OpenAICodexImageGenConfig(_GptImageLaneConfig):
    """Image generation through a ChatGPT subscription. The Responses model hosts the image tool."""

    issuer_url: str = "https://auth.openai.com"
    base_url: str = "https://chatgpt.com/backend-api/codex"
    refresh_token_env: str = Field(default="OPENAI_CODEX_REFRESH_TOKEN", min_length=1)
    keepalive: bool = True
    refresh_interval_hours: float = Field(default=24.0, ge=1, le=72)


class OpenAIImageGenConfig(_GptImageLaneConfig):
    """`[image_gen.openai]`: gpt-image on the platform API, billed per token; the cap is the
    project's enforced hard spend limit. `api_key_env` NAMES the key's env var, never the key."""

    api_key_env: str = Field(default="OPENAI_IMAGE_API_KEY", min_length=1)
    base_url: str = "https://api.openai.com/v1"


class ImageGenConfig(BaseModel):
    """Require explicit enablement and held reference images. A missing provider leaves
    generation unavailable. `provider` selects `xai`, `openai_codex`, `openai` or `vertex`."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    provider: str = "xai"
    state_dir: str = "/app/state"
    # A reference uploads to a third-party cloud, so off; when on, each reference is still
    # a Nora-held custody handle, never an external URL.
    allow_reference_images: bool = False

    xai: XaiImageGenConfig = XaiImageGenConfig()
    openai_codex: OpenAICodexImageGenConfig = OpenAICodexImageGenConfig()
    openai: OpenAIImageGenConfig = OpenAIImageGenConfig()
    vertex: VertexImageGenConfig = VertexImageGenConfig()


class MiniMaxCnVideoGenConfig(BaseModel):
    """MiniMax CN video model and provider settings."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    model: str = "MiniMax-H3"
    api_key_env: str = "MINIMAX_CN_API_KEY"
    host: str = "https://api.minimaxi.com"
    timeout_seconds: float = Field(default=45.0, gt=0)


class VideoGenConfig(BaseModel):
    """Explicit opt-in limits spend. Reference clips are billed alongside output and
    share a 15 s video input cap."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    provider: Literal["minimax_cn"] = "minimax_cn"
    resolution: Literal["480P"] = "480P"
    duration_seconds: int = Field(default=15, ge=4, le=15)
    # Explicit, never adaptive: the live API refuses adaptive for a reference task.
    ratio: str = "3:4"
    # The same privacy gate [image_gen] has.
    allow_reference_images: bool = False
    allow_reference_video: bool = False
    allow_reference_audio: bool = False
    reference_seconds: float = Field(default=6.0, ge=6.0, le=15.0)
    max_clips_per_room_per_day: int = Field(default=1, ge=0)

    minimax_cn: MiniMaxCnVideoGenConfig = MiniMaxCnVideoGenConfig()

    @model_validator(mode="before")
    @classmethod
    def _old_cap_key_is_refused(cls, data: object) -> object:
        if isinstance(data, dict) and "max_clips_per_day" in data:
            raise ValueError(
                "[video_gen] max_clips_per_day was renamed max_clips_per_room_per_day "
                "(2026-10-09): the cap now counts each room's clips separately, not all "
                "rooms together. Rename the key; it is not read under the old name"
            )
        return data

    @field_validator("ratio")
    @classmethod
    def _ratio_is_explicit(cls, value: str) -> str:
        text = value.strip()
        if text.lower() == "adaptive":
            raise ValueError(
                '[video_gen] ratio = "adaptive" is refused: the live API rejected it for a '
                'reference task on 2026-10-02. Name the ratio, e.g. "3:4"'
            )
        left, sep, right = text.partition(":")
        if not (sep and left.isdigit() and right.isdigit() and int(left) and int(right)):
            raise ValueError(f'[video_gen] ratio must be "W:H", e.g. "3:4"; got {value!r}')
        return text


class MusicConfig(BaseModel):
    """Optional Discord music playback and audio controller settings."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    idle_timeout_seconds: float = 300.0
    autoplay_enabled: bool = False
    autoplay_prewarm_seconds: float = 0.0
