"""`[api.services.<name>]`: the services the installation registers on Nora's private door."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, model_validator

from nora.domain.api import ContractName, ServiceRegistration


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

    def registrations(self) -> tuple[tuple[ServiceRegistration, str], ...]:
        """Each service's registration with the secret name of its recogniser."""
        return tuple(
            (ServiceRegistration(
                name=name, contracts=frozenset(service.contracts), kinds=frozenset(service.kinds),
                sources=frozenset(service.sources), platform_account=service.platform_account,
            ), service.recogniser_env)
            for name, service in self.services.items()
        )
