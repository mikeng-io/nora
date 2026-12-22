"""The `[api]` settings: the public door a process of its own serves."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class PublicDoorConfig(BaseModel):
    """`[api.public]`: off unless enabled; where it listens, the portal origin it binds a browser
    to, and its own share of the database."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = Field(default=False, strict=True)
    host: str = Field(default="127.0.0.1", min_length=1)
    # 0 lets the system choose a free port.
    port: int = Field(default=9111, ge=0, le=65535)
    portal_origin: str = ""
    pool_size: int = Field(default=4, ge=1, le=32)
    statement_timeout_seconds: float = Field(default=5.0, gt=0, le=60)


class ApiConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    public: PublicDoorConfig = PublicDoorConfig()
