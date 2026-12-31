"""The `[api]` settings: the public door a process of its own serves, the notices to devices, the
apps that learn from Nora's issuer who somebody is, and the services the installation registers on
her private door."""

from __future__ import annotations

import base64
import binascii
import re
from collections.abc import Mapping
from datetime import timedelta
from typing import Literal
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
from nora.domain.authentication import App, DiscordApplication
from nora.infra.push_keys import load_private_key

_THIS_MACHINE = frozenset({"127.0.0.1", "localhost"})
OPERATOR_TOKEN_NAME = "NORA_OPERATOR_TOKEN"  # noqa: S105 — a secret's name, not its value


class ServiceConfig(BaseModel):
    """One registered service. `recogniser_env` names the secret.toml entry that recognises its
    credential; Nora is never given the credential itself."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    contracts: tuple[ContractName, ...] = ()
    kinds: tuple[str, ...] = ()
    collections: tuple[str, ...] | None = None
    sources: tuple[str, ...] = ()
    platform_account: str | None = None
    # The outside service whose credential it is handed when one was given to Nora.
    connection: str | None = Field(default=None, min_length=1)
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
    pool_size: int = Field(default=10, ge=1, le=32)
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
        # Hydra's metadata may state its address with a final slash, and then it is named with one.
        if value.removesuffix("/") != f"{parsed.scheme}://{parsed.netloc}":
            raise ValueError(f"{info.field_name} must be an origin: no path")
        return value

    @model_validator(mode="after")
    def _issuer_needs_url(self) -> PublicDoorConfig:
        if self.issuer_url and not self.url:
            raise ValueError("issuer_url needs url")
        return self


_FIELD = 2**255 - 19
_ORDER_8 = 0x05fc536d880238b13933c6d305acdfd5f098eff289f4c345b027b2c28f95e826
#: The Ed25519 points of small order by their y, however it is written: a signature under one of
#: them can be made without any private key.
_SMALL_ORDER = frozenset({
    0, 1, _FIELD - 1, _FIELD, _FIELD + 1, _ORDER_8, _FIELD - _ORDER_8})


class AppDiscordConfig(BaseModel):
    """`[api.apps.<id>.discord]`: the Discord application that shows the app as an Activity, and
    its public key, both as Discord's developer portal gives them."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    application_id: str = Field(pattern=r"^[0-9]{1,20}$")
    public_key: str = Field(pattern=r"^[0-9a-fA-F]{64}$")

    @field_validator("public_key")
    @classmethod
    def _nobody_can_forge(cls, value: str) -> str:
        # The last bit is the sign of x and no part of y.
        if int.from_bytes(bytes.fromhex(value), "little") & (2**255 - 1) in _SMALL_ORDER:
            raise ValueError("public_key is one that anybody can sign for")
        return value


class AppConfig(BaseModel):
    """One app that learns who somebody is, named by its client id: what people call it, the
    address its page is at, the one address the issuer sends them back to, and how long it lets
    them stay, which its client at the issuer must say too."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(min_length=1, max_length=64)
    url: str
    redirect_url: str
    # An hour is Hydra's own, so a client registered without one agrees with it.
    stay_seconds: int = Field(default=3600, ge=300, le=86400)
    discord: AppDiscordConfig | None = None

    @field_validator("name")
    @classmethod
    def _named(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("name must not be blank")
        return value.strip()

    @field_validator("url", "redirect_url")
    @classmethod
    def _address(cls, value: str, info: ValidationInfo) -> str:
        parsed = urlsplit(value)
        # What the issuer sends back is a code: over plain http only to this very machine.
        here = parsed.scheme == "http" and parsed.hostname in _THIS_MACHINE
        if (not (parsed.scheme == "https" or here) or not parsed.hostname or "@" in parsed.netloc
                or "#" in value or "\\" in value or value != value.strip()
                or any(ch.isspace() or not ch.isprintable() for ch in value)):
            raise ValueError(f"{info.field_name} must be an https URL without credentials "
                             "or fragment")
        return value


def _host_of(url: str) -> tuple[str | None, int]:
    parsed = urlsplit(url)
    return parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80)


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

    # Where the private door listens. A service in another container, such as the wake gate, reaches
    # it only on 0.0.0.0: then every network Nora's container is on can, each caller by a credential
    # of its own. The port is never published.
    private_host: Literal["127.0.0.1", "0.0.0.0"] = "127.0.0.1"  # noqa: S104 — chosen, see above
    public: PublicDoorConfig = PublicDoorConfig()
    notifications: NotificationsConfig = NotificationsConfig()
    apps: dict[str, AppConfig] = Field(default_factory=dict)
    services: dict[str, ServiceConfig] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _apps_can_be_told(self) -> ApiConfig:
        if not self.apps:
            return self
        issuer = (self.public.issuer_url or self.public.url).removesuffix("/")
        # Hosts, not origins: a browser gives a cookie to every port of a host.
        own = {urlsplit(url).hostname for url in (self.public.portal_origin, self.public.url)}
        host, secure = urlsplit(issuer).hostname, issuer.startswith("https://")
        if not issuer or not (
                (secure or host in _THIS_MACHINE) if issuer == self.public.portal_origin
                else secure and host not in own):
            raise ValueError("[api.apps] needs [api.public] url, and the issuer over https at "
                             "portal_origin or on a host of its own")
        if any(not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", name) for name in self.apps):
            raise ValueError("an [api.apps] id is lower-case letters, digits and hyphens")
        # The issuer makes a person's number out of this host, so two apps on one would share it.
        hosts = [_host_of(app.redirect_url) for app in self.apps.values()]
        if len(hosts) != len(set(hosts)):
            raise ValueError("each of [api.apps] needs a redirect_url on a host of its own")
        # A page there acts with the session of whoever opens it, or stands where they sign in.
        if any(urlsplit(url).hostname in own | {host}
               for app in self.apps.values() for url in (app.url, app.redirect_url)):
            raise ValueError("an [api.apps] address must not be on the portal's own host "
                             "or the issuer's, whatever its port")
        # Discord signs for the application alone, so a note to one app would open its twin.
        shown = [app.discord.application_id for app in self.apps.values() if app.discord]
        if len(shown) != len(set(shown)):
            raise ValueError("each of [api.apps] needs a discord application_id of its own")
        return self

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

    def check_secrets(
        self, credentials: Mapping[str, str], *, starting: bool = False,
        extra_registrations: tuple[tuple[ServiceRegistration, str], ...] = (),
    ) -> None:
        """Refuse an operator token in a service credential's form, and each recogniser
        `recognise_services` refuses; no message names a value. A key notices cannot be signed
        with is refused too, except by a Nora that is `starting`: she runs without them."""
        if not starting:
            self.signing_key(credentials)
        if credentials.get(OPERATOR_TOKEN_NAME, "").startswith(SERVICE_CREDENTIAL_PREFIX):
            raise ValueError(f"{OPERATOR_TOKEN_NAME} has the form of a service credential; "
                             "give the operator a token of its own")
        recognise_services((registration, credentials.get(env, ""))
                           for registration, env in (*self.registrations(), *extra_registrations))

    def named_apps(self) -> tuple[App, ...]:
        """The apps the installation names."""
        return tuple(
            App(client_id=client_id, name=app.name, url=app.url, redirect_url=app.redirect_url,
                stay=timedelta(seconds=app.stay_seconds),
                discord=None if app.discord is None else DiscordApplication(
                    app.discord.application_id, bytes.fromhex(app.discord.public_key)))
            for client_id, app in self.apps.items())

    def registrations(self) -> tuple[tuple[ServiceRegistration, str], ...]:
        """Each service's registration with the secret name of its recogniser."""
        return tuple(
            (ServiceRegistration(
                name=name, contracts=frozenset(service.contracts), kinds=frozenset(service.kinds),
                sources=frozenset(service.sources), platform_account=service.platform_account,
                collections=(None if service.collections is None
                             else frozenset(service.collections)),
                connection=service.connection,
            ), service.recogniser_env)
            for name, service in self.services.items()
        )


def check_notices(api: ApiConfig, *, identity_backend: str) -> None:
    """Refuse notices without managed identity, whose sign-ins the devices belong to."""
    if api.notifications.enabled and identity_backend != "managed":
        raise ValueError('[api.notifications] needs [identity] backend = "managed"')


class CardsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False


def check_cards(cards: CardsConfig, *, public_api: bool) -> None:
    """Refuse cards nobody could see or answer: the public API alone serves them."""
    if cards.enabled and not public_api:
        raise ValueError(
            "[cards] enabled needs [api.public] enabled: no card would be seen, no draft approved")
