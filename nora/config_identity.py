"""Select the file or managed identity backend at startup.

The file backend reloads identity and policy. The managed backend uses
Kratos, Keto and PostgreSQL through the same ports.
"""

from __future__ import annotations

import re
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from nora.domain.authentication import AuthenticationMethod
from nora.domain.identity import id_kinds


class ManagedOryConfig(BaseModel):
    """Ory endpoints, environment-variable names for optional credentials, and how fresh a
    person's proof must be."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    deploy_ory: bool = Field(default=False, strict=True)
    kratos_admin_url: str = ""
    kratos_public_url: str = ""
    # Hydra's private admin listener, the issuer of client sign-ins; empty: there are none.
    hydra_admin_url: str = ""
    keto_read_url: str = ""
    keto_write_url: str = ""
    # Env-var names for optional bearer keys on the Ory listeners — never
    # values. Empty means the listeners authenticate by network position
    # alone, which is the dev setup's shape.
    kratos_admin_key_env: str = ""
    keto_key_env: str = ""
    # Set when the addresses are an AWS API Gateway's: each call is signed as this process's role.
    region: str = Field(default="", pattern=r"^[a-z0-9-]*$")
    timeout_seconds: float = Field(default=5.0, gt=0, le=60)
    # How recent a person's proof must be before an act that needs fresh proof
    # (docs/design/web/sign-in.md#fresh-proof).
    fresh_proof_seconds: float = Field(default=300.0, ge=30, le=900)
    # Platforms whose own sign-in opens the portal. Kratos must hold Discord's client.
    sign_in_providers: tuple[Literal["discord", "telegram"], ...] = ()
    # Env-var names for the client that @BotFather gives, which the public door itself holds.
    telegram_client_id_env: str = "AUTH_TELEGRAM_ID"
    telegram_client_secret_env: str = "AUTH_TELEGRAM_SECRET"  # noqa: S105 — names an env var

    @model_validator(mode="after")
    def _region_signs_for_its_own_gateway(self) -> ManagedOryConfig:
        """A signed call carries people's session tokens, so it goes to that gateway alone."""
        if not self.region:
            return self
        for name in ("kratos_admin_key_env", "keto_key_env"):
            if getattr(self, name):
                raise ValueError(
                    f"[identity.managed] region and {name} are two ways to be let in: set one")
        host = rf"[a-z0-9]+\.execute-api\.{self.region}\.amazonaws\.com"
        for name in ("kratos_admin_url", "kratos_public_url", "keto_read_url", "keto_write_url",
                     "hydra_admin_url"):
            address = getattr(self, name)
            if address and not address.startswith("https://"):
                raise ValueError(f"[identity.managed] {name} must be https when region is set")
            if address and not re.fullmatch(rf"https://{host}(/[a-z0-9-]+)*", address):
                raise ValueError(
                    f"[identity.managed] {name} must be an API Gateway of region {self.region}: "
                    f"https://ID.execute-api.{self.region}.amazonaws.com/DOOR, and no more")
        return self


class ProvisioningScopeConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["workspace", "unit", "space", "room"]
    id: str = Field(min_length=1)

    @field_validator("id")
    @classmethod
    def _named_scope(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("a provisioning scope requires an id")
        return value


class ProvisioningServiceConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    token_env: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    sources: frozenset[str] = Field(min_length=1)
    scopes: tuple[ProvisioningScopeConfig, ...] = Field(min_length=1)

    @field_validator("sources")
    @classmethod
    def _known_sources(cls, values: frozenset[str]) -> frozenset[str]:
        if any(not id_kinds(value) for value in values):
            raise ValueError("provisioning sources must name known identity platforms")
        return values


class AuthenticationIssuerConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    key_env: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    methods: dict[AuthenticationMethod, str] = Field(min_length=1)

    @field_validator("methods")
    @classmethod
    def _provider_provenance(cls, values: dict[AuthenticationMethod, str]
                             ) -> dict[AuthenticationMethod, str]:
        if any(not value.strip() for value in values.values()):
            raise ValueError("authentication methods require provider provenance")
        return values


class OnboardingCollectionConfig(BaseModel):
    """Require an explicit collection, scope and authenticated provisioning service under the same
    admission check as roster updates."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(min_length=1)
    service: str = Field(min_length=1)
    platform: str = Field(min_length=1)
    collection: str = Field(min_length=1)
    scope: ProvisioningScopeConfig
    audience: Literal["collection", "room"] = "collection"

    @field_validator("platform")
    @classmethod
    def _known_platform(cls, value: str) -> str:
        if not id_kinds(value):
            raise ValueError(
                f"unknown platform {value!r}: no id-kind vocabulary declared"
            )
        return value


class OnboardingConfig(BaseModel):
    """Declare managed collection mappings and reconciliation cadence. Missing or empty collections
    disable implicit onboarding."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    collections: tuple[OnboardingCollectionConfig, ...] = ()
    interval_seconds: float = Field(default=300.0, ge=15.0, le=86400.0)
    retry_seconds: float = Field(default=60.0, ge=5.0, le=86400.0)

    @field_validator("collections")
    @classmethod
    def _distinct_rules(
        cls, value: tuple[OnboardingCollectionConfig, ...]
    ) -> tuple[OnboardingCollectionConfig, ...]:
        names = [c.name for c in value]
        if len(names) != len(set(names)):
            raise ValueError("onboarding collection names must be distinct")
        keys = [(c.service, c.platform, c.collection) for c in value]
        if len(keys) != len(set(keys)):
            raise ValueError(
                "duplicate onboarding collection: one service+platform+"
                "collection may carry only one rule"
            )
        return value


class IdentityBackendConfig(BaseModel):
    """File identity reloads local data every three seconds. Managed identity requires all service
    URLs. Switching graphs requires a restart."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    backend: Literal["file", "managed"] = "file"
    managed: ManagedOryConfig = ManagedOryConfig()
    provisioning: dict[str, ProvisioningServiceConfig] = Field(default_factory=dict)
    authentication: dict[str, AuthenticationIssuerConfig] = Field(default_factory=dict)
    onboarding: OnboardingConfig = Field(default_factory=OnboardingConfig)

    @model_validator(mode="after")
    def _managed_needs_its_services(self) -> IdentityBackendConfig:
        if any(not name.strip() for name in {*self.provisioning, *self.authentication}):
            raise ValueError("management services require a nonblank identity")
        if self.backend != "managed" and self.onboarding.collections:
            raise ValueError(
                "[identity.onboarding] collections require backend = \"managed\""
            )
        for rule in self.onboarding.collections:
            service = self.provisioning.get(rule.service)
            if service is None:
                raise ValueError(
                    f"onboarding collection {rule.name!r} names a service not "
                    "declared in [identity.provisioning]"
                )
            if rule.platform not in service.sources:
                raise ValueError(
                    f"onboarding collection {rule.name!r}: service "
                    f"{rule.service!r} is not approved for platform "
                    f"{rule.platform!r}"
                )
            if rule.scope not in service.scopes:
                raise ValueError(
                    f"onboarding collection {rule.name!r}: service "
                    f"{rule.service!r} is not approved for scope "
                    f"{rule.scope.kind}={rule.scope.id!r}"
                )
            if (rule.audience == "collection") == (rule.scope.kind == "room"):
                raise ValueError(
                    f"onboarding collection {rule.name!r}: audience "
                    f"{rule.audience!r} requires scope.kind "
                    f"{'room' if rule.audience == 'room' else 'non-room'} — a "
                    "collection-wide roster can never grant room membership"
                )
        if self.backend != "managed":
            return self
        required = {
            "kratos_admin_url": self.managed.kratos_admin_url,
            "keto_read_url": self.managed.keto_read_url,
            "keto_write_url": self.managed.keto_write_url,
        }
        missing = [name for name, url in required.items() if not url.strip()]
        if missing:
            raise ValueError(
                f"[identity.managed] {missing} must name the private Ory "
                "listeners when backend = \"managed\""
            )
        given = required | ({"hydra_admin_url": self.managed.hydra_admin_url}
                            if self.managed.hydra_admin_url else {})
        for name, url in given.items():
            parsed = urlsplit(url)
            if parsed.scheme not in ("http", "https") or not parsed.hostname:
                raise ValueError(
                    f"[identity.managed] {name} must be an http(s) URL to the "
                    "service's private listener"
                )
            if parsed.username or parsed.password:
                raise ValueError(
                    f"[identity.managed] {name} carries credentials — name the "
                    "env var instead"
                )
        return self
