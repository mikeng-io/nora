"""Google Cloud and Vertex AI configuration models (`[google_cloud]`, Vertex lanes)."""

from __future__ import annotations

import re

from pydantic import BaseModel, ConfigDict, Field, field_validator

_LOCATION_RE = re.compile(r"^(?:global|us|eu|[a-z]{2,16}-[a-z0-9]{2,16}\d+)$")


def _check_location(value: str, *, allow_empty: bool) -> str:
    trimmed = value.strip()
    if not trimmed and allow_empty:
        return ""
    if not _LOCATION_RE.fullmatch(trimmed):
        raise ValueError("location must be 'global', 'us', 'eu', or a region like 'us-central1'")
    return trimmed


class GoogleCloudConfig(BaseModel):
    """Shared GCP Service Account settings for Vertex AI and Cloud APIs.

    `credentials_env` names the env var holding inline JSON or a key file path.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    credentials_env: str = Field(default="GOOGLE_CLOUD_SERVICE_ACCOUNT_JSON", min_length=1)
    project_id: str = ""
    location: str = Field(default="global", min_length=1)
    timeout_seconds: float = Field(default=20.0, gt=0)

    @field_validator("location")
    @classmethod
    def _validate_location(cls, value: str) -> str:
        return _check_location(value, allow_empty=False)


class VertexImageGenConfig(BaseModel):
    """`[image_gen.vertex]`: Vertex AI Gemini/Nano Banana image settings.

    Uses `[google_cloud]` credentials; empty `location` inherits `[google_cloud].location`.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    model: str = Field(default="gemini-3.1-flash-image", min_length=1)
    quality_model: str = Field(default="gemini-nano-banana-3", min_length=1)
    location: str = ""
    timeout_seconds: float = Field(default=120.0, gt=0)
    #: Vertex AI Gemini image models accept up to 14 reference images.
    max_reference_images: int | None = Field(default=None, ge=1, le=14)

    @field_validator("location")
    @classmethod
    def _validate_location(cls, value: str) -> str:
        return _check_location(value, allow_empty=True)


class VertexTtsConfig(BaseModel):
    """`[speech.tts.vertex]`: Google Cloud Vertex AI Gemini-TTS settings.

    Uses the shared `[google_cloud]` Service Account credentials. `location`
    inherits `[google_cloud].location` when empty (`"global"` by default).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    model: str = Field(default="gemini-3.8-flash-tts", min_length=1)
    location: str = ""
    language_code: str = Field(default="yue-HK", min_length=1)
    timeout_seconds: float = Field(default=30.0, gt=0)

    @field_validator("location")
    @classmethod
    def _validate_location(cls, value: str) -> str:
        return _check_location(value, allow_empty=True)
