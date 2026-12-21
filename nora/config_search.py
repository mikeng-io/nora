"""`[search]`: web search and the ordered backends a page fetch reads through."""

from __future__ import annotations

import re
from ipaddress import ip_address, ip_network
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator

# A compose service name starts with a letter, which no numeric spelling of an address does.
_SERVICE_NAME = re.compile(r"[A-Za-z][A-Za-z0-9-]*")
_PRIVATE_NETWORKS = tuple(ip_network(block) for block in (
    "127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "::1/128", "fc00::/7",
))


class TavilyBackendConfig(BaseModel):
    """Tavily search options. Resolve the API key from the named environment variable."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    api_key_env: str = "TAVILY_API_KEY"
    url: str = "https://api.tavily.com/search"
    extract_url: str = "https://api.tavily.com/extract"
    search_depth: Literal["basic", "advanced"] = "basic"
    extract_depth: Literal["basic", "advanced"] = "basic"
    # Tavily relevance scores support a cutoff. Exa uses its own ranking without a
    # comparable floor. 0.0 disables it; if every result drops, the read is nothing_found.
    min_score: float = Field(default=0.1, ge=0.0, le=1.0)


class ExaBackendConfig(BaseModel):
    """Exa search and extraction options with an environment-supplied key."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    api_key_env: str = "EXA_API_KEY"
    url: str = "https://api.exa.ai/search"
    contents_url: str = "https://api.exa.ai/contents"
    # The deep* modes routinely outrun [search] timeout_seconds: raise it before choosing one.
    type: Literal[
        "instant", "fast", "auto", "deep-lite", "deep", "deep-reasoning"
    ] = "auto"
    # Exa maxAgeHours: cached page age before a fresh fetch; 0 always crawls, -1 always cached.
    fetch_max_age_hours: int = Field(default=24, ge=-1, le=720)


class FirecrawlBackendConfig(BaseModel):
    """Nora's own scraper, which `web_fetch` reads through first. An empty `url` leaves it
    unconfigured. It is self-hosted only, so it takes no key and no public host."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    url: str = ""
    # The scrape is given two seconds less, so it answers before the client gives up.
    timeout_seconds: float = Field(default=20.0, gt=2.0)

    # A compose service name, or a private or loopback address: a hosted scraper would
    # receive every URL she reads.
    @field_validator("url")
    @classmethod
    def _self_hosted_only(cls, value: str) -> str:
        if not value:
            return value
        parts = urlsplit(value)
        host = (parts.hostname or "").rstrip(".")
        try:
            address = ip_address(host)
        except ValueError:
            local = _SERVICE_NAME.fullmatch(host) is not None
        else:
            local = any(address in block for block in _PRIVATE_NETWORKS)
        if parts.scheme not in ("http", "https") or parts.username or not local:
            raise ValueError(
                "search.firecrawl.url must be Nora's own scraper: http(s) to a compose service "
                "name or a private address, never api.firecrawl.dev or another public host"
            )
        return value


FetchBackendName = Literal["tavily", "exa", "firecrawl"]


class SearchConfig(BaseModel):
    """Providers fetch URLs on their own network. Keep size clamps independent of backend selection
    so changing search or extraction providers cannot silently change prompt budgets."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    provider: Literal["tavily", "exa"] = "tavily"
    # The backends `web_fetch` reads through: one name, or a list tried in order. Empty
    # means Firecrawl when its `url` is set, then `provider`.
    fetch_provider: Literal[""] | FetchBackendName | tuple[FetchBackendName, ...] = ""
    max_results: int = Field(default=5, ge=1, le=20)
    content_max_chars: int = Field(default=1500, ge=1)
    extract_max_chars: int = Field(default=3000, ge=1)
    timeout_seconds: float = 12.0
    tavily: TavilyBackendConfig = TavilyBackendConfig()
    exa: ExaBackendConfig = ExaBackendConfig()
    firecrawl: FirecrawlBackendConfig = FirecrawlBackendConfig()

    @field_validator("fetch_provider")
    @classmethod
    def _a_fetch_order_names_each_backend_once(cls, value: Any) -> Any:
        if isinstance(value, tuple) and (not value or len(set(value)) != len(value)):
            raise ValueError("search.fetch_provider as a list names each backend once")
        return value

    @property
    def fetch_order(self) -> tuple[str, ...]:
        """The configured fetch backends, first to last."""
        if isinstance(self.fetch_provider, tuple):
            return self.fetch_provider
        if self.fetch_provider:
            return (self.fetch_provider,)
        return ("firecrawl", self.provider) if self.firecrawl.url else (self.provider,)

    @property
    def api_key_env(self) -> str:
        """Derive the key variable from the selected backend to avoid conflicting settings."""
        return self.exa.api_key_env if self.provider == "exa" else self.tavily.api_key_env
