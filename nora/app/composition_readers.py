from __future__ import annotations

import functools
import logging
from collections.abc import Mapping
from contextlib import AsyncExitStack
from typing import Any

from sqlalchemy.ext.asyncio import AsyncEngine

from nora.access import IdentityAccess
from nora.agent.dreamer import HomeRoom
from nora.app.area_screen import screened_area
from nora.app.startup import StartupError
from nora.config import Config
from nora.domain.ports import (
    ExternalFilesSource,
    PageFetcher,
    ReverseGeocoder,
    SearchProvider,
)
from nora.infra.google.auth import GoogleCredentials
from nora.infra.search import FetchChain, FirecrawlFetcher
from nora.infra.sql import create_sql_engine
from nora.persons import Persons
from nora.policy import Policy

"""Policy- and persons-derived readers for the composition root."""


log = logging.getLogger("nora.app.composition")


async def graph_read_dependencies(
    stack: AsyncExitStack, cfg: Config,
) -> tuple[Policy, Persons | None, AsyncEngine, IdentityAccess]:
    """Open the graph database with its configured, policy-scoped identity access."""
    from nora.app.cli import _database_url, _persons, _policy
    from nora.app.composition_stores import managed_identity

    policy = _policy(cfg)
    persons = _persons(cfg) if cfg.identity.backend == "file" else None
    engine = create_sql_engine(_database_url(cfg))
    stack.push_async_callback(engine.dispose)
    managed = await managed_identity(cfg, persons, policy, engine)
    if managed.session is not None:
        stack.push_async_callback(managed.session.close)
    access: IdentityAccess = managed.services.access
    await access.refresh_aliases(ttl_seconds=0)
    return policy, persons, engine, access


def _hosted_provider(cfg: Config, name: str) -> SearchProvider | None:
    """The hosted backend `name` with its own key, or None when that key is unset."""
    backend = cfg.search.exa if name == "exa" else cfg.search.tavily
    key = cfg.credentials.get(backend.api_key_env, "")
    if not key:
        log.warning(
            "[search.%s] api_key_env names an unset variable — that backend is unavailable", name
        )
        return None
    if name == "exa":
        from nora.infra.search import ExaSearchProvider

        return ExaSearchProvider(
            api_key=key,
            url=cfg.search.exa.url,
            contents_url=cfg.search.exa.contents_url,
            search_type=cfg.search.exa.type,
            max_results=cfg.search.max_results,
            content_max_chars=cfg.search.content_max_chars,
            extract_max_chars=cfg.search.extract_max_chars,
            fetch_max_age_hours=cfg.search.exa.fetch_max_age_hours,
            timeout_seconds=cfg.search.timeout_seconds,
        )
    from nora.infra.search import TavilySearchProvider

    return TavilySearchProvider(
        api_key=key,
        url=cfg.search.tavily.url,
        max_results=cfg.search.max_results,
        search_depth=cfg.search.tavily.search_depth,
        content_max_chars=cfg.search.content_max_chars,
        timeout_seconds=cfg.search.timeout_seconds,
        extract_url=cfg.search.tavily.extract_url,
        extract_depth=cfg.search.tavily.extract_depth,
        extract_max_chars=cfg.search.extract_max_chars,
        min_score=cfg.search.tavily.min_score,
    )


def search_provider(cfg: Config)-> SearchProvider | None:

    """The configured web search backend, or None when it is off or has no key."""
    return _hosted_provider(cfg, cfg.search.provider) if cfg.search.enabled else None


def fetch_provider(cfg: Config) -> FetchChain | None:
    """The ordered backends `web_fetch` reads through, or None when none can be built: the
    search client then serves both verbs."""
    if not cfg.search.enabled:
        return None
    backends: list[tuple[str, PageFetcher]] = []
    for name in cfg.search.fetch_order:
        client: PageFetcher | None
        if name != "firecrawl":
            client = _hosted_provider(cfg, name)
        elif cfg.search.firecrawl.url:
            client = FirecrawlFetcher(
                url=cfg.search.firecrawl.url,
                timeout_seconds=cfg.search.firecrawl.timeout_seconds,
                extract_max_chars=cfg.search.extract_max_chars,
            )
        else:
            log.warning("fetch_provider names firecrawl but [search.firecrawl] url is empty")
            client = None
        if client is not None:
            backends.append((name, client))
    return FetchChain(backends) if backends else None


#: `[google]` fields that each hold a variable NAME; their values stay in the env.
_GOOGLE_ENV_FIELDS = ("client_id_env", "client_secret_env", "refresh_token_env")


def google_credentials(cfg: Config, *, metrics: Any)-> GoogleCredentials | None:

    """Share one identity across enabled Google services. Missing credentials make the service
    unavailable without blocking boot. Warn with the variable name only to keep values private."""
    if not cfg.external_files.enabled:
        return None
    names = tuple(getattr(cfg.google, field) for field in _GOOGLE_ENV_FIELDS)
    values = [cfg.credentials.get(name, "").strip() for name in names]
    missing = [name for name, value in zip(names, values, strict=True) if not value]
    if missing:
        log.warning(
            "[google] %s unset; every Google service answers unavailable (run "
            "scripts/google_auth.py, put the values in .env)", ", ".join(missing),
        )
        return None
    client_id, client_secret, refresh_token = values
    return GoogleCredentials(
        token_url=cfg.google.token_url,
        client_id=client_id,
        client_secret=client_secret,
        refresh_token=refresh_token,
        metrics=metrics,
    )


def external_files_source(
    cfg: Config, google: GoogleCredentials | None,
) -> ExternalFilesSource | None:
    """The shared-file source the open tool reads through, or None:
    `[external_files]` off, or no Google identity (`google_credentials`). None answers the open
    `unavailable`; recording a link as a handle needs none of this."""
    if not cfg.external_files.enabled or google is None:
        return None
    from nora.infra.external_files.google_drive import GoogleDriveSource

    return GoogleDriveSource(
        credentials=google, drive_url=cfg.external_files.drive_url,
        sheets_url=cfg.external_files.sheets_url,
    )


def scope_home_rooms(allowlist: Any)-> dict[str, HomeRoom]:

    """Index every policy ID form and reject collisions at startup because last-match resolution
    could authorize an adapter in another unit's room."""
    out: dict[str, HomeRoom] = {}
    seen: dict[str, tuple[str, str, str]] = {}
    for conv in allowlist.rooms():
        home = HomeRoom(
            unit=conv.unit,
            platform=conv.platform,
            conversation_id=conv.primary_id,
            conversation_type="group",
            location_trusted=conv.location,
        )
        identity = (conv.unit, conv.platform, conv.primary_id)
        for cid in conv.ids:
            prior = seen.get(cid)
            if prior is not None and prior != identity:
                raise StartupError(
                    "two policy rooms share a conversation id "
                    f"({prior[1]} in {prior[0]!r} and {conv.platform} in "
                    f"{conv.unit!r}); an id must name one room"
                )
            seen[cid] = identity
            out[cid] = home
    return out


def social_person_units(allowlist: Any)-> dict[str, tuple[str, ...]]:

    """Preserve policy order for charges and announcements. Open rooms establish no named
    membership."""
    out: dict[str, list[str]] = {}
    # ponytail: a person's units are a FILE fact — a guild entry's `persons` lists them for
    # every channel it expands into — so `conversations` is the source here; `rooms()` would
    # drop them whenever the directory cannot enumerate the guild.
    for conv in allowlist.conversations:
        if conv.persons is None or not conv.unit:
            continue
        for person in sorted(conv.persons):
            units = out.setdefault(person, [])
            if conv.unit not in units:
                units.append(conv.unit)
    return {person: tuple(units) for person, units in out.items()}


def social_unit_rooms(allowlist: Any)-> dict[str, tuple[tuple[str, str], ...]]:

    """`unit -> every (platform, conversation_id)` of its rooms, sorted: the
    rooms the social poller may read an item through. `rooms()`, not
    `conversations`, so a channel discovered through a server entry counts."""
    return {
        unit: tuple(
            (c.platform, rid) for c in allowlist.rooms() if c.unit == unit for rid in sorted(c.ids)
        )
        for unit in {c.unit for c in allowlist.rooms() if c.unit}
    }


def reverse_geocoder(
    cfg: Config, environ: Mapping[str, str], cache_store: Any,
) -> ReverseGeocoder | None:
    """Return None without credentials or an endpoint. Place reads can use geocoding independently
    of presence."""
    if cfg.presence.geocode_provider == "hkgov":
        hkgov_token = environ.get(cfg.presence.hkgov_token_env, "")
        if hkgov_token and cfg.presence.hkgov_geocode_url:
            from nora.infra.geocode_hkgov import HKGovGeocoder

            return HKGovGeocoder(
                service_url=cfg.presence.hkgov_geocode_url,
                token=hkgov_token,
                lang_zh=cfg.presence.hkgov_lang_zh,
                lang_en=cfg.presence.hkgov_lang_en,
                cache_store=cache_store,
                area_screen=functools.partial(
                    screened_area, content_checks=cfg.content_checks.enabled
                ),
            )
        return None
    maps_key = environ.get(cfg.presence.geocode_api_key_env, "")
    if maps_key:
        from nora.infra.geocode import GoogleGeocoder

        return GoogleGeocoder(
            api_key=maps_key,
            url=cfg.presence.google_geocode_url,
            cache_store=cache_store,
            area_screen=functools.partial(screened_area, content_checks=cfg.content_checks.enabled),
        )
    return None
