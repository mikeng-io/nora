"""The `[api]` settings: who serves the public door, and the services the installation registers
on Nora's private door."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from nora.domain.api import (
    SERVICE_CREDENTIAL_PREFIX,
    ContractName,
    ServiceRegistration,
    recognise_services,
)

OPERATOR_TOKEN_NAME = "NORA_OPERATOR_TOKEN"  # noqa: S105 — a secret's name, not its value


class ServiceConfig(BaseModel):
    """One registered service. `recogniser_env` names the secret.toml entry that recognises its
    credential; Nora is never given the credential itself."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    contracts: tuple[ContractName, ...] = ()
    kinds: tuple[str, ...] = ()
    sources: tuple[str, ...] = ()
    platform_account: str | None = None
    recogniser_env: str = Field(min_length=1)


#: Who serves the public door: nobody, the running Nora, or `nora public-door`, a process of
#: its own.
DoorServer = Literal["nobody", "nora", "public-door"]


class PublicDoorConfig(BaseModel):
    """`[api.public]`: who serves the door, nobody by default; where it listens, the portal origin
    it binds a browser to, and its own share of the database."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    served_by: DoorServer = "nobody"
    host: str = Field(default="127.0.0.1", min_length=1)
    # 0 lets the system choose a free port.
    port: int = Field(default=9111, ge=0, le=65535)
    portal_origin: str = ""
    pool_size: int = Field(default=4, ge=1, le=32)
    statement_timeout_seconds: float = Field(default=5.0, gt=0, le=60)


class ApiConfig(BaseModel):
    """Nora's API settings. By default no public door is served and no service is admitted."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    public: PublicDoorConfig = PublicDoorConfig()
    services: dict[str, ServiceConfig] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _registrations_hold(self) -> ApiConfig:
        self.registrations()
        return self

    def check_secrets(self, credentials: Mapping[str, str]) -> None:
        """Refuse an operator token in a service credential's form, and each recogniser
        `recognise_services` refuses; no message names a value."""
        if credentials.get(OPERATOR_TOKEN_NAME, "").startswith(SERVICE_CREDENTIAL_PREFIX):
            raise ValueError(f"{OPERATOR_TOKEN_NAME} has the form of a service credential; "
                             "give the operator a token of its own")
        recognise_services((registration, credentials.get(env, ""))
                           for registration, env in self.registrations())

    def registrations(self) -> tuple[tuple[ServiceRegistration, str], ...]:
        """Each service's registration with the secret name of its recogniser."""
        return tuple(
            (ServiceRegistration(
                name=name, contracts=frozenset(service.contracts), kinds=frozenset(service.kinds),
                sources=frozenset(service.sources), platform_account=service.platform_account,
            ), service.recogniser_env)
            for name, service in self.services.items()
        )
