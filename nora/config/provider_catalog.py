"""The model providers a release knows by itself, each at its fixed address, so that a new
installation is given a key and a model without a `[providers.<name>]` table. The file may change
what is sent to one or add its own; nothing asked over the API makes an address
(docs/design/system/settings.md)."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from types import MappingProxyType
from typing import Any

from nora.config.models import ProviderConfig

CATALOG: Mapping[str, ProviderConfig] = MappingProxyType({
    "openai": ProviderConfig(
        base_url="https://api.openai.com/v1", api_key_env="OPENAI_API_KEY",
        accepts=("image", "audio")),
    "openrouter": ProviderConfig(
        base_url="https://openrouter.ai/api/v1", api_key_env="OPENROUTER_API_KEY",
        accepts=("image", "audio", "video")),
    "gemini": ProviderConfig(
        base_url="https://generativelanguage.googleapis.com/v1beta/openai",
        api_key_env="GEMINI_API_KEY", accepts=("image", "audio", "video")),
    "anthropic": ProviderConfig(
        base_url="https://api.anthropic.com/v1", api_key_env="ANTHROPIC_API_KEY",
        accepts=("image",)),
})


def _bound(table: Mapping[str, Any]) -> Iterator[tuple[Any, str]]:
    """Each variable of a key that the raw tables send to an address, with that address."""
    for key in ("base_url", "url", "endpoint"):
        if isinstance(address := table.get(key), str) and address:
            yield table.get("api_key_env"), address.rstrip("/")
    for below in table.values():
        if isinstance(below, Mapping):
            yield from _bound(below)


def offered(data: Mapping[str, Any]) -> dict[str, ProviderConfig]:
    """The catalogue without each provider whose key the file already sends somewhere else: who
    may choose a provider could otherwise have the key of the host's own server sent to it."""
    bound = tuple(_bound(data))
    return {name: preset for name, preset in CATALOG.items() if all(
        env != preset.api_key_env or address == preset.base_url for env, address in bound)}


def _named(data: Mapping[str, Any]) -> Iterator[Any]:
    """The provider of each job in the raw tables."""
    def table(of: Any, key: str) -> Mapping[str, Any]:
        found = of.get(key) if isinstance(of, Mapping) else None
        return found if isinstance(found, Mapping) else {}

    jobs = (*table(data, "model_routes").values(),
            *table(table(data, "media"), "describe").values(), table(data, "llm"))
    return (job.get("provider") for job in jobs if isinstance(job, Mapping))


def with_catalog(
    data: Mapping[str, Any], known: Mapping[str, ProviderConfig],
) -> dict[str, Any]:
    """The raw tables with each of the `known` providers that a job names. The others stay out:
    an unused one is no part of a configuration, and asks for no key. One that the file has a
    table for is the host's own choice, and is completed from the catalogue."""
    declared = data.get("providers", {})
    if not isinstance(declared, Mapping):  # the config model says what is wrong with it
        return dict(data)
    providers = dict(declared)
    for name, preset in CATALOG.items():
        own = providers.get(name)
        # A table that says where it is stands alone, as it did before there was a catalogue.
        if isinstance(own, Mapping) and not {"base_url", "api", "region"} & own.keys():
            providers[name] = {**preset.model_dump(exclude_unset=True), **own}
    for name in _named(data):
        if isinstance(name, str) and name in known and name not in providers:
            providers[name] = known[name].model_dump(exclude_unset=True)
    return {**data, "providers": providers} if providers else dict(data)
