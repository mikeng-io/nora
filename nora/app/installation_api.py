"""Route declaration for `system` `installations`: what this installation of Nora offers and allows,
the same one item for everyone signed in (docs/design/api/contracts.md)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import datetime
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

from nora.conversation import ATTACHMENTS_MAX
from nora.domain.api import (
    PEOPLE_AND_MCP,
    ContractName,
    Page,
    Read,
    ReadOutcome,
    ReadRequest,
    Scope,
    ScopeKind,
)
from nora.domain.values import now_utc
from nora.infra.sql.features import FeatureName, SqlFeatures
from nora.web.v1 import CollectionRoute, open_to_mcp

if TYPE_CHECKING:
    from nora.config import Config

log = logging.getLogger("nora.app.installation_api")

_DAY_SECONDS = 86_400
_SOURCE = "system.installations"
#: Every web app starts with this read, so the rest of it never waits longer for the record.
_FEATURES_SECONDS = 2.0


@open_to_mcp("size", "count", "media_types", "voice_seconds")
class Uploads(BaseModel):
    """What may be sent to Nora with a message."""

    size: int = Field(description="The most bytes one file may have.")
    count: int = Field(description="The most files one message may carry.")
    media_types: list[str] | None = Field(description="The types taken; null for every type.")
    voice_seconds: int | None = Field(
        description="The longest a voice note may be; null when only its size counts.")


@open_to_mcp("name", "url")
class NamedApp(BaseModel):
    """An app that learns from Nora who somebody is, and nothing more."""

    name: str = Field(description="What people call it.")
    url: str = Field(description="Where its own page is.")


@open_to_mcp("id", "timezone", "uploads", "apps", "features")
class InstallationItem(BaseModel):
    """What a person's client needs to know of the Nora it speaks with. What is switched off is
    null. No setting's name, host of Nora's, version or credential's presence belongs in it."""

    id: str = Field(description="Always `installation`: there is one.")
    timezone: str = Field(description="The IANA name of the zone that Nora's days are in.")
    map_seconds: int | None = Field(
        description="How far back the map goes: a position is kept for so long. Null while no "
        "positions are read.")
    notification_key: str | None = Field(
        description="What a browser registers for, as its `applicationServerKey`, to be told that "
        "Nora wrote: base64url without padding. Null while devices are not told.")
    uploads: Uploads | None = Field(description="Null while no files are taken in.")
    apps: list[NamedApp] = Field(
        description="The apps, such as a game, where people come in as who they are at Nora. "
        "Empty where the installation names none.")
    features: list[FeatureName] = Field(
        description="The features of the web app that are switched on. A client shows nothing of "
        "one that is not named. Empty also where that cannot be told, and then the answer is not "
        "complete.")


def takes_files(cfg: Config) -> bool:
    """Whether people can send files in: the door keeps them in the object store alone."""
    return cfg.media.enabled and cfg.media.rustfs.enabled


def installation_item(cfg: Config) -> InstallationItem:
    """What the settings say this installation offers."""
    presence, notifications, media = cfg.presence, cfg.api.notifications, cfg.media
    return InstallationItem(
        id="installation", timezone=cfg.cognition.timezone,
        map_seconds=presence.retention_days * _DAY_SECONDS if presence.enabled else None,
        notification_key=notifications.public_key if notifications.enabled else None,
        uploads=Uploads(size=media.max_bytes, count=ATTACHMENTS_MAX, media_types=None,
                        voice_seconds=None) if takes_files(cfg) else None,
        apps=[NamedApp(name=app.name, url=app.url) for app in cfg.api.named_apps()],
        features=[])


def installations_route(
    installation: InstallationItem, *, features: SqlFeatures | None = None,
    clock: Callable[[], datetime] = now_utc,
) -> CollectionRoute[InstallationItem]:
    """Declare `system` `installations`: one item, read from the settings the door started with
    and, for what is switched under Manage, from the record at each call."""

    async def _list(_request: ReadRequest) -> Read[Page[InstallationItem]]:
        failed: tuple[str, ...] = ()
        on: list[FeatureName] = []
        try:
            async with asyncio.timeout(_FEATURES_SECONDS):
                changes = {} if features is None else await features.newest_changes()
            on = [name for name, change in changes.items() if change.turned_on]
        except Exception as exc:  # noqa: BLE001 — a feature that cannot be told is not shown
            log.error("features unavailable: %s", type(exc).__name__)
            failed = ("system.features",)
        item = installation.model_copy(update={"features": on})
        return Read(outcome=ReadOutcome.OK, payload=Page(items=(item,), order="id"),
                    observed_at=clock(), source=_SOURCE, failed_sources=failed,
                    complete=not failed, scope=Scope(kind=ScopeKind.INSTALLATION))

    return CollectionRoute(
        contract=ContractName.SYSTEM, collection="installations", stable_name="installations",
        summary="Tell what this installation of Nora offers and allows.",
        item_type=InstallationItem, callers=PEOPLE_AND_MCP, list_handler=_list,
        description="What this installation of Nora offers and allows: one item, the same for "
        "everyone signed in.",
    )
