"""`[api.services.<name>]`: the services the installation registers on Nora's private door."""

from __future__ import annotations

from collections.abc import Mapping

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


class ApiConfig(BaseModel):
    """Nora's API settings. No service registered is the default, and admits none."""

    model_config = ConfigDict(extra="forbid", frozen=True)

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
