"""The `[api]` settings: the public door a process of its own serves, and the services the
installation registers on Nora's private door."""

from __future__ import annotations

from collections.abc import Mapping
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationInfo,
    field_validator,
    model_validator,
)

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


class PublicDoorConfig(BaseModel):
    """`[api.public]`: off unless enabled; where it listens, the portal origin it binds a browser
    to, the URLs a client signs in by, and its own share of the database."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = Field(default=False, strict=True)
    host: str = Field(default="127.0.0.1", min_length=1)
    # 0 lets the system choose a free port.
    port: int = Field(default=9111, ge=0, le=65535)
    portal_origin: str = ""
    # Nora's own public URL, which every client sign-in's token names as its audience, and her
    # issuer's as its own metadata states it, empty for the same URL.
    url: str = ""
    issuer_url: str = ""
    pool_size: int = Field(default=4, ge=1, le=32)
    statement_timeout_seconds: float = Field(default=5.0, gt=0, le=60)

    @field_validator("url", "issuer_url")
    @classmethod
    def _public_url(cls, value: str, info: ValidationInfo) -> str:
        if not value:
            return value
        parsed = urlsplit(value)
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname or "@" in parsed.netloc
                or parsed.query or parsed.fragment or any(ch.isspace() for ch in value)):
            raise ValueError(f"{info.field_name} must be an http(s) URL without credentials")
        if info.field_name == "url" and value != f"{parsed.scheme}://{parsed.netloc}":
            raise ValueError("url must be an origin: no path and no final slash")
        return value

    @model_validator(mode="after")
    def _issuer_needs_url(self) -> PublicDoorConfig:
        if self.issuer_url and not self.url:
            raise ValueError("issuer_url needs url")
        return self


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
