"""Route declaration for `system` `setups`: how this Nora is connected, which model does what and
which parts are on, for whoever looks after the primary unit or the instance
(docs/design/web/manage.md).

It is told from the settings the door started with and from what the running Nora recorded. No key,
address, phone number or account is ever read for it."""

from __future__ import annotations

import functools
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Literal, Protocol

from pydantic import BaseModel, Field

from nora.app.installation_api import takes_files
from nora.app.operator_caller import PEOPLE_ALONE, who_did
from nora.app.status_api import ByManagement, RecordedHealth
from nora.config.models import SETTABLE_ROUTES, MediaModality, ModelRoute
from nora.domain.api import (
    CallerKind,
    ContractName,
    Page,
    Read,
    ReadOutcome,
    ReadRequest,
    Scope,
    ScopeKind,
)
from nora.domain.managed import OutcomeStatus
from nora.domain.source_health import PartNow, RecordedPart
from nora.domain.values import now_utc
from nora.infra.sql.features import FEATURES, FeatureName, SqlFeatures
from nora.infra.sql.settings import Stored
from nora.infra.sql.setup_reads import Running
from nora.web.v1 import CollectionRoute, PersonRef

if TYPE_CHECKING:
    from nora.config import Config
    from nora.policy import Policy

log = logging.getLogger("nora.app.setup_api")

_SOURCE = "system.setups"
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
#: The health part that tells of Life360.
_POSITIONS = "positions"

ConnectionState = Literal["connected", "partly", "needs_you", "not_working", "unknown", "off"]
ConnectionName = Literal["signal", "whatsapp", "discord", "instagram", "telegram", "life360"]
Job = Literal["talking", "remembering", "searching", "looking", "watching", "listening",
              "speaking", "drawing", "filming"]
PartName = Literal["documents", "cards", "web", "helpers", "computer", "files", "faces", "map",
                   "routes", "playing", "social", "music", "notices"]


class ConnectionItem(BaseModel):
    """One way in for messages, or for where people are."""

    id: ConnectionName
    state: ConnectionState = Field(
        description="`needs_you` where its account was signed out or turned away, which only a "
        "person mends; `unknown` where its last sign of life is too old.")
    since: datetime | None = Field(
        description="Null while it is off or unknown, and where it began before the record goes.")
    last_message_at: datetime | None = Field(
        description="When anybody but Nora last wrote in a group room there. Null for none, and "
        "for Life360.")


class ModelItem(BaseModel):
    """The model that does one job. A job that is switched off is not there."""

    job: Job
    name: str


class PartItem(BaseModel):
    """An optional part, and whether it is on."""

    id: PartName
    on: bool


class FeatureItem(BaseModel):
    """A feature of everybody's web app, switched by the `management` operations
    `turn_on_feature` and `turn_off_feature`. One that was never switched is off."""

    id: FeatureName
    on: bool
    changed_by: PersonRef | None = Field(
        description="Null where it was done at the host, and while it was never switched.")
    changed_at: datetime | None


class SetupItem(BaseModel):
    """This Nora as she runs. Of all of it only `features` are changed through this API."""

    id: str = Field(description="Always `setup`: there is one.")
    version: str | None = Field(description="Null where her own start did not record one.")
    started_at: datetime | None
    connections: list[ConnectionItem]
    models: list[ModelItem]
    parts: list[PartItem]
    plugins: list[str]
    features: list[FeatureItem]


class SetupReads(Protocol):
    """What the record says of the installation; each raises when it cannot be read."""

    async def running(self) -> Running | None: ...

    async def last_messages(self, rooms: Mapping[str, frozenset[str]]) -> dict[str, int]: ...


#: The names people go by, for those who have one.
PersonNames = Callable[[frozenset[str]], Awaitable[Mapping[str, str]]]


def as_started(cfg: Config, started: Stored | None) -> Config:
    """The settings with the models of Nora's last start, as far as that said them. She takes up
    her first one by herself, and this process began before it."""
    if started is None:
        return cfg

    def said(table: str) -> dict[str, str]:
        return {name: str(started.get(f"{table}.{name}") or "") for name in ("provider", "model")}

    main, known = said("llm"), cfg.known_providers
    routes = {**cfg.model_routes, **{
        purpose: ModelRoute(**said(f"model_routes.{purpose}")) for purpose in SETTABLE_ROUTES
        if f"model_routes.{purpose}.provider" in started}}
    named = {main["provider"], *(route.provider for route in routes.values())} - {""}
    if not named <= known.keys():  # the file was changed in between
        return cfg
    return cfg.model_copy(update={
        "providers": {**cfg.providers, **{name: known[name] for name in sorted(named)}},
        "model_routes": routes, "llm": cfg.llm.model_copy(update=main)})


def _describes(cfg: Config, modality: MediaModality) -> str:
    """The model that tells her of a picture, a film or a sound; empty for none."""
    one = cfg.media.describer_for(modality)
    if not cfg.media.enabled or one is None or not one.enabled:
        return ""
    route = cfg.model_routes.get("vision", ModelRoute())
    if one.provider or not (one.model or (modality == "image" and route.model)):
        return one.model
    return cfg.model_name("vision", one.model)


def _models(cfg: Config, started: Stored | None) -> list[ModelItem]:
    cfg = as_started(cfg, started)
    speech, image, video = cfg.speech, cfg.image_gen, cfg.video_gen
    spoken = speech.tts.vertex.model if speech.tts.provider == "vertex" else speech.tts.provider
    lane = getattr(image, image.provider, None)
    named: tuple[tuple[Job, str], ...] = (
        ("talking", cfg.llm.model),
        ("remembering", cfg.model_name("dreamer", cfg.dreamer_model())),
        # The part after `@` is the checksum of its file.
        ("searching",
         cfg.memory.index.embedder_model.partition("@")[0] if cfg.memory.index.embed else ""),
        ("looking", _describes(cfg, "image")),
        ("watching", _describes(cfg, "video")),
        ("listening", speech.stt.model if speech.stt.enabled else _describes(cfg, "audio")),
        ("speaking", spoken if speech.tts.enabled else ""),
        ("drawing", str(getattr(lane, "model", "") or image.provider) if image.enabled else ""),
        ("filming", video.minimax_cn.model if video.enabled else ""),
    )
    return [ModelItem(job=job, name=name) for job, name in named if name]


def _switches(cfg: Config) -> list[PartItem]:
    on: dict[PartName, bool] = {
        "documents": cfg.documents.enabled, "cards": cfg.cards.enabled,
        "web": cfg.search.enabled, "helpers": cfg.subagent.enabled,
        "computer": cfg.computer.enabled, "files": takes_files(cfg),
        "faces": cfg.media.recognition.enabled, "map": cfg.presence.enabled,
        "routes": cfg.route.enabled,
        "playing": cfg.online.enabled or cfg.platforms.discord.enabled,
        "social": cfg.social.enabled or cfg.social.instagram.enabled,
        "music": cfg.music.enabled, "notices": cfg.api.notifications.enabled,
    }
    return [PartItem(id=name, on=state) for name, state in on.items()]


@dataclass(frozen=True)
class Setup:
    """The settings as they may be told, and the reads of what changes while she runs."""

    connected_by: Mapping[ConnectionName, RecordedPart | None]
    models: Callable[[Stored | None], list[ModelItem]]
    parts: tuple[PartItem, ...]
    plugins: tuple[str, ...]
    policy: Policy
    health: RecordedHealth
    reads: SetupReads
    features: SqlFeatures
    names: PersonNames
    clock: Callable[[], datetime] = now_utc

    @classmethod
    def from_config(
        cls, cfg: Config, policy: Policy, health: RecordedHealth, reads: SetupReads, *,
        features: SqlFeatures, names: PersonNames,
        clock: Callable[[], datetime] = now_utc,
    ) -> Setup:
        recorded = {part.id: part for part in health.parts}
        chats: tuple[ConnectionName, ...] = (
            "signal", "whatsapp", "discord", "instagram", "telegram")
        ways: dict[ConnectionName, RecordedPart | None] = {
            name: recorded.get(f"platform.{name}") for name in chats}
        ways["life360"] = recorded.get(_POSITIONS)
        return cls(ways, functools.partial(_models, cfg), tuple(_switches(cfg)),
                   tuple(sorted(cfg.plugins.enabled)), policy, health, reads,
                   features, names, clock)

    async def item(self, at: datetime) -> SetupItem:
        stands = await self.health.stands_since(
            [part for part in self.connected_by.values() if part is not None], at)
        # One nobody has given its account is off, as one switched off is.
        states = {part: stand for part, stand in stands.items() if not stand[0].absent}
        rooms: dict[str, set[str]] = {}
        for room in self.policy.rooms():
            rooms.setdefault(room.platform, set()).update(room.ids)
        said = await self.reads.last_messages(
            {platform: frozenset(ids) for platform, ids in rooms.items()})
        running = await self.reads.running()
        return SetupItem(
            id="setup", version=None if running is None else running.version,
            started_at=None if running is None else running.started_at,
            connections=[
                ConnectionItem(
                    id=name,
                    state=_state(None if part is None or part.id not in states
                                 else states[part.id][0]),
                    since=None if part is None or part.id not in states else states[part.id][1],
                    last_message_at=_at(said.get(name)) if part is not None else None)
                for name, part in self.connected_by.items()],
            models=self.models(None if running is None else running.settings),
            parts=list(self.parts), plugins=list(self.plugins),
            features=await self._features())

    async def _features(self) -> list[FeatureItem]:
        changes = await self.features.newest_changes()
        people = await who_did((change.person_id for change in changes.values()), self.names)
        return [
            FeatureItem(id=name, on=False, changed_by=None, changed_at=None)
            if (change := changes.get(name)) is None else
            FeatureItem(id=name, on=change.turned_on, changed_at=change.changed_at,
                        changed_by=people.get(change.person_id))
            for name in FEATURES]


def _state(now: PartNow | None) -> ConnectionState:
    if now is None:
        return "off"
    if now.state == "unavailable":
        return "needs_you" if now.reason in ("signed_out", "refused") else "not_working"
    states: Mapping[str, ConnectionState] = {"ok": "connected", "degraded": "partly"}
    return states.get(now.state, "unknown")


def _at(ms: int | None) -> datetime | None:
    return None if ms is None else _EPOCH + timedelta(milliseconds=ms)


def setups_route(
    setup: Setup, *, by_management: ByManagement,
    callers: frozenset[CallerKind] = PEOPLE_ALONE,
) -> CollectionRoute[SetupItem]:
    """Declare `system` `setups`: one item. `by_management` says who may be told; anybody else
    is answered as if there were none."""

    async def _list(request: ReadRequest) -> Read[Page[SetupItem]]:
        observed_at = setup.clock()

        async def _read(theirs: bool) -> SetupItem | None:
            return await setup.item(observed_at) if theirs else None

        scope = Scope(kind=ScopeKind.SELF)
        try:
            outcome, item = await by_management(request.caller, _read)
        except Exception as exc:  # noqa: BLE001 — fail closed; the error's text may quote a row
            log.error("setup read unavailable: %s", type(exc).__name__)
            outcome, item = None, None
        if outcome is None or outcome.status is not OutcomeStatus.COMPLETE:
            return Read(outcome=ReadOutcome.UNAVAILABLE, payload=None, observed_at=observed_at,
                        source=_SOURCE, scope=scope, failed_sources=(_SOURCE,), complete=False)
        if item is None:
            return Read(outcome=ReadOutcome.NOTHING_FOUND, payload=None, observed_at=observed_at,
                        source=_SOURCE, scope=scope)
        return Read(outcome=ReadOutcome.OK, payload=Page(items=(item,), order="id"),
                    observed_at=observed_at, source=_SOURCE, scope=scope)

    return CollectionRoute(
        contract=ContractName.SYSTEM, collection="setups", stable_name="setups",
        summary="Tell how this Nora is connected and which parts are on.",
        item_type=SetupItem, callers=callers, list_handler=_list,
        description="How this Nora is connected, which model does what and which parts are on: "
        "one item, for whoever holds a management action on the primary unit or the instance, and "
        "nothing found for anybody else.",
    )
