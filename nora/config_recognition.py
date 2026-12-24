"""The `[media.recognition]` settings: the face recogniser, and whether members are asked first."""

from __future__ import annotations

from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator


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
