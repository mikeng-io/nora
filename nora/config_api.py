"""The `[api]` settings: the public door a process of its own serves, the notices to devices, and
the services the installation registers on Nora's private door."""

from __future__ import annotations

import base64
import binascii
from collections.abc import Mapping
from urllib.parse import urlsplit

from cryptography.hazmat.primitives.asymmetric.ec import EllipticCurvePrivateKey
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
from nora.infra.push_keys import load_private_key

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
    # False serves no change stream, for a door where each open stream is paid for by the second.
    live_changes: bool = Field(default=True, strict=True)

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


class NotificationsConfig(BaseModel):
    """`[api.notifications]`: telling a device that Nora wrote to the portal, off unless enabled.
    The key pair is the installation's own; `private_key_env` names the private half."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = Field(default=False, strict=True)
    public_key: str = ""
    private_key_env: str = ""

    @model_validator(mode="after")
    def _has_a_key(self) -> NotificationsConfig:
        if self.enabled and not _is_public_key(self.public_key):
            raise ValueError("[api.notifications] public_key is not one that "
                             "`nora auth notifications` prints")
        if self.enabled and not self.private_key_env.strip():
            raise ValueError("[api.notifications] private_key_env is unset")
        return self


def _is_public_key(value: str) -> bool:
    """An uncompressed P-256 point, base64url without padding, as browsers take it."""
    if len(value) != 87:
        return False
    try:
        raw = base64.b64decode(value + "=", altchars=b"-_", validate=True)
    except (ValueError, binascii.Error):
        return False
    return len(raw) == 65 and raw[0] == 4


class ApiConfig(BaseModel):
    """Nora's API settings. By default no public door is served and no service is admitted."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    public: PublicDoorConfig = PublicDoorConfig()
    notifications: NotificationsConfig = NotificationsConfig()
    services: dict[str, ServiceConfig] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _registrations_hold(self) -> ApiConfig:
        self.registrations()
        return self

    @model_validator(mode="after")
    def _notices_name_the_portal(self) -> ApiConfig:
        # A push service is told whom to turn to, and takes only an https address or a mailbox.
        if self.notifications.enabled and not self.public.portal_origin.startswith("https://"):
            raise ValueError("[api.notifications] needs an https [api.public] portal_origin")
        return self

    def signing_key(self, credentials: Mapping[str, str]) -> EllipticCurvePrivateKey | None:
        """What notices are signed with, None while they are off; raises when it is missing or
        not the public key's, naming no value."""
        settings = self.notifications
        if not settings.enabled:
            return None
        try:
            return load_private_key(
                credentials.get(settings.private_key_env, ""), public=settings.public_key)
        except ValueError as exc:
            raise ValueError(f"[api.notifications] {settings.private_key_env}: {exc}") from None

    def check_secrets(self, credentials: Mapping[str, str], *, starting: bool = False) -> None:
        """Refuse an operator token in a service credential's form, and each recogniser
        `recognise_services` refuses; no message names a value. A key notices cannot be signed
        with is refused too, except by a Nora that is `starting`: she runs without them."""
        if not starting:
            self.signing_key(credentials)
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


def check_notices(api: ApiConfig, *, identity_backend: str) -> None:
    """Refuse notices without managed identity, whose sign-ins the devices belong to."""
    if api.notifications.enabled and identity_backend != "managed":
        raise ValueError('[api.notifications] needs [identity] backend = "managed"')
