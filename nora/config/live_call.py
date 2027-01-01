"""The `[live_call]` settings: talking with Nora aloud from the web app."""

from __future__ import annotations

import re
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

_Name = Annotated[str, StringConstraints(min_length=1, max_length=200, strip_whitespace=True)]

Provider = Literal["google", "qwen"]
_DEFAULTS: dict[Provider, dict[str, str]] = {
    "google": {"model": "gemini-3.8-live", "location": "asia-south1", "voice": "Aoede"},
    "qwen": {"model": "qwen3.8-omni-flash-realtime", "location": "ap-southeast-1", "voice": "Kiki"},
}
_LOCATION = re.compile(r"^[a-z0-9-]+$")

#: What the call host is registered as in `[api.services]`, and the one line it may open there.
CALL_HOST_SERVICE = "call-host"
CALL_HOST_LINE = "voice.live-passes"
_LOOPBACK = ("127.0.0.1", "localhost", "::1")


class LiveCallConfig(BaseModel):
    """Off, there is no call and the web app shows none. A call sends the person's voice, and the
    camera's pictures while it is on, to the speech model's provider with what Nora tells and
    finds."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    #: Who may call, by person id. Nobody else is offered a call, members of the unit included.
    people: tuple[_Name, ...] = ()
    #: Tell her who is in view, as `[media.recognition]` lets her. That must be on too.
    recognition: bool = False

    provider: Provider = "google"
    model: str = Field(default="gemini-3.8-live", min_length=1)
    #: Region where the speech model runs (Vertex AI location or QwenCloud region).
    location: str = Field(default="asia-south1", min_length=1)
    voice: str = Field(default="Aoede", min_length=1)
    language: str = Field(default="yue-HK", min_length=1)
    #: Credential env name for `provider = "qwen"` (`[google_cloud]` owns Google's).
    api_key_env: str = Field(default="QWEN_CLOUD_API_KEY", min_length=1)

    #: A call in which nobody speaks ends after so long, and the page says so shortly before.
    quiet_seconds: float = Field(default=30.0, ge=10, le=600)
    notice_seconds: float = Field(default=10.0, ge=3, le=60)
    longest_seconds: float = Field(default=600.0, ge=60, le=3600)

    #: Where the call host answers the public door, and where Nora answers the call host.
    host_url: str = "http://call-host:9114"
    nora_url: str = "http://nora:9110"
    #: The public door's credential for the call host, what recognises it there, and the call
    #: host's own for Nora. `nora auth service` issues each pair.
    door_credential_env: str = Field(default="CALL_HOST_DOOR_CREDENTIAL", min_length=1)
    door_recogniser_env: str = Field(default="CALL_HOST_DOOR_RECOGNISER", min_length=1)
    credential_env: str = Field(default="CALL_HOST_CREDENTIAL", min_length=1)

    @model_validator(mode="before")
    @classmethod
    def _provider_defaults(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        provider = data.get("provider", "google")
        defaults = _DEFAULTS.get(provider)
        if defaults is None:
            return data
        filled = dict(data)
        for key, value in defaults.items():
            if key not in filled or filled[key] is None:
                filled[key] = value
        return filled

    @model_validator(mode="after")
    def _holds_together(self) -> LiveCallConfig:
        if self.enabled and not self.people:
            raise ValueError("[live_call] enabled needs people: nobody could call")
        if self.notice_seconds >= self.quiet_seconds:
            raise ValueError("[live_call] notice_seconds must be shorter than quiet_seconds")
        if not _LOCATION.fullmatch(self.location):
            raise ValueError(
                "[live_call] location must contain only lowercase letters, digits and hyphens")
        for name in ("host_url", "nora_url"):
            address = urlsplit(getattr(self, name))
            if address.scheme != "http" or not address.hostname or address.path not in ("", "/"):
                raise ValueError(f"[live_call] {name} must be an http address on Nora's network")
        return self


def check_live_call(settings: LiveCallConfig, cfg: Any) -> None:
    """Refuse calls together with what they cannot be had with, in the whole configuration."""
    if not settings.enabled:
        return
    if cfg.content_checks.enabled:
        raise ValueError("[live_call] cannot be on with [content_checks]: her words are heard "
                         "as she makes them, before anything could read them")
    if not cfg.api.public.enabled:
        raise ValueError("[live_call] needs [api.public] enabled")
    if cfg.api.private_host in _LOOPBACK and urlsplit(settings.nora_url).hostname not in _LOOPBACK:
        raise ValueError('[live_call] needs [api] private_host = "0.0.0.0": the call host is '
                         "another container")
    if settings.recognition and not cfg.media.recognition.enabled:
        raise ValueError("[live_call] recognition needs [media.recognition] enabled")
    service = cfg.api.services.get(CALL_HOST_SERVICE)
    if service is None or CALL_HOST_LINE not in (service.collections or ()):
        raise ValueError(f"[live_call] needs [api.services.{CALL_HOST_SERVICE}] with contracts = "
                         f'["voice"] and collections = ["{CALL_HOST_LINE}"]')
