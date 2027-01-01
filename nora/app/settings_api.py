"""Route declarations for `management` `settings`, `doctrine-layers` and `configuration-changes`:
how she is set, which version of her doctrine runs and what was changed, for whoever may manage
settings, and of the changes those of connections for whoever may manage credentials
(docs/design/web/control-panel.md «Behaviour», «What she did and used»)."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from nora.app.connections_api import manages_credentials
from nora.app.known_services import known_services
from nora.app.operator_caller import PEOPLE_ALONE, who_did
from nora.app.status_api import ByManagement, managed_read, read_of_held
from nora.config.settings import SETTINGS, Reader, Setting, same
from nora.domain.access_contract import Action
from nora.domain.api import (
    DEFAULT_PAGE_LIMIT,
    CallerKind,
    ContractName,
    InvalidCursorError,
    Page,
    Read,
    ReadRequest,
    decode_cursor,
    encode_cursor,
)
from nora.domain.connections import ConnectionRefusal
from nora.domain.managed import Outcome
from nora.domain.values import now_utc
from nora.infra.sql.setting_reads import (
    CHANGES_OF_CONNECTIONS,
    CHANGES_OF_SETTINGS,
    ChangeOf,
    ChangeOutcome,
    ConfigurationChange,
    Layer,
    Set,
    SqlSettingReads,
    change_id,
)
from nora.infra.sql.setting_requests import SqlSettingRequests
from nora.people import Reach
from nora.web.v1 import CollectionRoute, PersonRef

if TYPE_CHECKING:
    from nora.config import Config
    from nora.infra.sql.settings import Stored, Value

log = logging.getLogger("nora.app.settings_api")

#: As `change_id` makes them.
_CHANGE_ID = re.compile(r"[0-9a-f]{32}")
SettingValue = bool | int | float | str
_MODEL = ("llm.provider", "llm.model")
#: The names people go by, for those who have one.
PersonNames = Callable[[frozenset[str]], Awaitable[Mapping[str, str]]]


def manages_settings(reach: Reach) -> bool:
    """Whether they may manage the settings of this instance, which are held at the top alone."""
    return any(item.kind == "instance" and Action.MANAGE_SETTINGS in item.actions
               for item in reach.resources)


#: Who is told of the changes that each kind of operation makes: whoever may make them. Those of
#: resources come here, with who may manage rooms on each.
_TOLD: tuple[tuple[Callable[[Reach], bool], frozenset[str]], ...] = (
    (manages_settings, frozenset(CHANGES_OF_SETTINGS)),
    (manages_credentials, frozenset(CHANGES_OF_CONNECTIONS)))


def told_changes(reach: Reach) -> frozenset[str]:
    """The kinds of operation whose changes they may read."""
    return frozenset[str]().union(*(kinds for may, kinds in _TOLD if may(reach)))


class SettingWords(BaseModel):
    """What a setting is called and does, in one language."""

    name: str
    about: str = Field(description="What it does, in a sentence.")
    choices: dict[str, str] = Field(
        description="What its choices are called. One that is not here is shown as it is.")
    unit: str | None = Field(description="In what a number is counted.")


class SettingItem(BaseModel):
    """One declared choice of how she behaves."""

    id: str = Field(description="Its name in the declaration, such as `llm.reasoning_effort`.")
    slug: str = Field(description="Its short name, as an address holds it: `reasoning-effort`.")
    area: Literal["thinks", "does", "speaks", "keeps"] = Field(
        description="The question it stands under: how she thinks, what she may do, when she "
        "speaks unasked, what she keeps.")
    words: dict[str, SettingWords] = Field(
        description="By language: `en`, `zh-Hant-HK` and `zh-Hans`.")
    kind: Literal["text", "number", "flag"]
    choices: list[str] | None = Field(
        description="Every value it takes, in order. Null where any that fits will do.")
    least: float | None = Field(description="The least a number may be, itself allowed.")
    most: float | None = Field(description="The most a number may be, itself allowed.")
    whole: bool = Field(description="Whether a number has to be a whole one.")
    value: SettingValue | None = Field(
        description="What is set, or the default where nothing is. Null: it must be set.")
    standard: bool = Field(description="Whether nothing is set, so that the default holds.")
    default: SettingValue | None = Field(
        description="Null: there is none, and it can't be set back.")
    applies: Literal["at_once", "next_start"] = Field(description="When a change of it counts.")
    runs: SettingValue | None = Field(
        description="What runs now, where that is another until the next start.")
    runs_known: bool = Field(
        description="Whether it is known what runs. False until a Nora that records it started, "
        "and always with `readers`: then nobody may say that a change is applied.")
    readers: list[Reader] = Field(
        description="The processes beside Nora's own whose work goes by it, each from its own "
        "start. The position collector stops at once where it is switched off.")
    ignored: SettingValue | None = Field(
        description="What is stored and does not hold, because this release does not allow it. "
        "`value` is then what holds instead, and a change names this one as `seen`.")
    more: Literal["costs", "reaches", "keeps"] | None = Field(
        description="What there is more of the further up its value is: a higher number, on, or "
        "a choice further down the list. Of a text without choices any other value may.")
    at_host: bool = Field(
        description="Whether the host's file holds it, so that it is here to read alone.")
    changed_at: datetime | None = Field(
        description="When what is set was set. Null while the default or the host's file holds.")
    changed_by: PersonRef | None = Field(description="Null where it was done at the host.")


class DoctrineLayerItem(BaseModel):
    """Which version of one layer of her doctrine runs, and nothing of what it says."""

    id: Layer
    version: str = Field(description="Another one once any of its words changed.")
    since: datetime = Field(description="When she loaded her doctrine last.")


class SetRates(BaseModel):
    """What was set as the price of a model: what a million tokens cost, as decimal numbers."""

    currency: str
    input: str
    cached: str
    output: str
    since: datetime | None = Field(
        description="From when it counts. Null: for every recorded call.")


class ConfigurationChangeItem(BaseModel):
    """One change of how this Nora is set up."""

    model_config = ConfigDict(populate_by_name=True)

    id: str
    change: ChangeOf = Field(
        description="All but `setting` and `price` are of a connection. `connected`: somebody said "
        "that the account a credential belongs to is meant.")
    subject: str = Field(
        description="What was changed, by its id, such as a connection's. It may be there no more.")
    name: str | None = Field(
        description="What an outside service is called. Null for all else, and where none is "
        "known.")
    before: SettingValue | SetRates | None = Field(
        description="Null: nothing was set, or it is of a connection, where none is told.")
    after: SettingValue | SetRates | None = Field(
        description="Null: it was set back, or it is of a connection, where none is told.")
    at: datetime = Field(description="When it was asked for.")
    by: PersonRef | None = Field(description="Null where it was done at the host.")
    outcome: ChangeOutcome = Field(
        description="`running` and `failed` are of a connection alone, which is tried after it was "
        "asked for. One that failed changed nothing.")
    reason: ConnectionRefusal | None = Field(
        description="Why it failed, as the operation itself tells it.")


@dataclass(frozen=True)
class DoorSettings:
    """How she is set, from the record, or from the host's file as this process read it, and what
    is asked to be changed of it."""

    cfg: Config
    record: SqlSettingReads
    requests: SqlSettingRequests
    names: PersonNames
    clock: Callable[[], datetime] = now_utc

    @property
    def at_host(self) -> bool:
        return self.cfg.settings.source == "file"

    async def settings(self) -> Page[SettingItem]:
        stored: Stored = {}
        who: Mapping[str, Set] = {}
        if not self.at_host:
            stored, who = await self.record.settings_now()
        started = await self.record.settings_at_start()
        people = await who_did((one.by for one in who.values()), self.names)
        # The first look at the time zones reads the disk.
        items = await asyncio.to_thread(lambda: tuple(
            self._item(one, stored, started, who.get(one.name), people)
            for one in SETTINGS.values()))
        return Page(items=items, order="declared")

    def _item(
        self, one: Setting, stored: Stored, started: Stored | None, who: Set | None,
        people: Mapping[str | None, PersonRef],
    ) -> SettingItem:
        ignored: Value | None = None
        default = one.unset(self.cfg)
        filed = None if one.name in stored else self.cfg.still_in_file.get(one.name)
        at_host = self.at_host or filed is not None
        held = (one.of(self.cfg) if self.at_host
                else filed if filed is not None else stored.get(one.name, default))
        standard = same(held, default) if at_host else one.name not in stored
        if not self.at_host and one.name in stored and not one.allows(stored[one.name]):
            ignored = stored[one.name]
            held = default if one.shut is None else one.shut
        # What counts at once is taken up by the running Nora within a second or so; the host's
        # file is read at a start alone.
        applies = "next_start" if at_host else one.applies
        if not self.at_host and one.name in _MODEL and started is not None and not started.get(
                "llm.model"):
            applies = "at_once"  # she runs without one, and starts again as soon as she has it
        known = not one.readers and (
            applies == "at_once" or (started is not None and one.name in started))
        ran = held if applies == "at_once" or started is None else started.get(one.name)
        choices = one.choices or (
            tuple(self.cfg.known_providers) if one.name.endswith(".provider") else ())
        return SettingItem.model_validate({
            "id": one.name, "slug": one.slug, "area": one.area, "kind": one.kind,
            "words": {language: {
                "name": said.name, "about": said.about, "choices": dict(said.choices),
                "unit": said.unit} for language, said in one.words.items()},
            "choices": list(choices) or None, "least": one.bounds.get("ge"),
            "most": one.bounds.get("le"), "whole": one.whole, "value": held,
            "standard": standard, "default": default, "applies": applies,
            "runs": ran if known and not same(ran, held) else None, "runs_known": known,
            "readers": list(one.readers),
            "ignored": ignored, "more": one.more, "at_host": at_host,
            "changed_at": None if who is None else who.at,
            "changed_by": None if who is None else people.get(who.by)})

    async def layers(self) -> Page[DoctrineLayerItem]:
        found = await self.record.doctrine_layers()
        return Page(items=tuple(DoctrineLayerItem(
            id=one.name, version=one.version, since=one.since) for one in found),
            order="authority", complete=bool(found))

    async def changes(
        self, kinds: frozenset[str], cursor: str | None, limit: int,
    ) -> Page[ConfigurationChangeItem]:
        """Those made by operations of `kinds`, as if there were no others."""
        found = await self.record.configuration_changes(
            kinds=kinds, limit=limit + 1, before=_before(cursor))
        more, found = len(found) > limit, found[:limit]
        people = await who_did((one.by for one in found), self.names)
        return Page(
            items=tuple(self._change(one, people) for one in found),
            # Only what the item tells: the operation's own id opens more than this list does.
            order="at desc", next_cursor=encode_cursor({
                "v": 2, "at": found[-1].at.astimezone(UTC).isoformat(),
                "id": change_id(found[-1])}) if more else None)

    async def change(self, kinds: frozenset[str], id_: str) -> ConfigurationChangeItem | None:
        # The search goes through every change, so nothing else is looked for.
        if _CHANGE_ID.fullmatch(id_) is None:
            return None
        found = await self.record.configuration_changes(kinds=kinds, limit=1, only=id_)
        people = await who_did((one.by for one in found), self.names)
        return next((self._change(one, people) for one in found), None)

    def _change(
        self, one: ConfigurationChange, people: Mapping[str | None, PersonRef],
    ) -> ConfigurationChangeItem:
        name = None
        if one.of not in ("setting", "price"):
            name = next((s.name for s in known_services(self.cfg) if s.id == one.name), None)
        return ConfigurationChangeItem.model_validate({
            "id": change_id(one), "change": one.of, "subject": one.name, "name": name,
            "before": one.before, "after": one.after, "at": one.at, "by": people.get(one.by),
            "outcome": one.outcome, "reason": one.reason})


def _before(cursor: str | None) -> tuple[datetime, str] | None:
    if cursor is None:
        return None
    data = decode_cursor(cursor)
    at, id_ = data.get("at"), data.get("id")
    if (set(data) != {"v", "at", "id"} or data["v"] != 2 or not isinstance(at, str)
            or not isinstance(id_, str) or _CHANGE_ID.fullmatch(id_) is None):
        raise InvalidCursorError("invalid configuration changes cursor")
    try:
        when = datetime.fromisoformat(at)
    except ValueError as exc:
        raise InvalidCursorError("invalid configuration changes cursor") from exc
    if when.utcoffset() != timedelta(0):
        raise InvalidCursorError("invalid configuration changes cursor")
    return when, id_


def settings_routes(
    reads: DoorSettings, *, by_management: ByManagement,
    by_changes: Callable[..., Awaitable[tuple[Outcome, Any | None]]],
    callers: frozenset[CallerKind] = PEOPLE_ALONE,
) -> tuple[CollectionRoute[Any], ...]:
    """Declare the three reads. `by_management` says who may manage settings, and `by_changes`
    whose changes somebody is told, by `told_changes`; anybody else is answered as if there were
    none."""

    async def _told(request: ReadRequest, source: str, page: Callable[[], Any]) -> Read[Any]:
        return await managed_read(request, source, page, by_management=by_management,
                                  clock=reads.clock, log=log)

    async def _settings(request: ReadRequest) -> Read[Page[SettingItem]]:
        return await _told(request, "management.settings", reads.settings)

    async def _layers(request: ReadRequest) -> Read[Page[DoctrineLayerItem]]:
        return await _told(request, "management.doctrine-layers", reads.layers)

    async def _of_changes(
        request: ReadRequest, read: Callable[[frozenset[str]], Awaitable[Any]],
    ) -> Read[Any]:
        return await read_of_held(request, "management.configuration-changes", read,
                                  by_management=by_changes, clock=reads.clock, log=log)

    async def _changes(request: ReadRequest) -> Read[Page[ConfigurationChangeItem]]:
        return await _of_changes(request, lambda kinds: reads.changes(
            kinds, request.cursor, request.limit or DEFAULT_PAGE_LIMIT))

    async def _one_change(request: ReadRequest) -> Read[ConfigurationChangeItem]:
        return await _of_changes(request, lambda kinds: reads.change(kinds, request.item_id or ""))

    return (
        CollectionRoute(
            contract=ContractName.MANAGEMENT, collection="settings", stable_name="settings",
            summary="List how Nora is set.", item_type=SettingItem, callers=callers,
            list_handler=_settings,
            description="Every declared setting with its words, what it takes, its value, what "
            "runs and who changed it; for whoever may manage settings, and nothing found for "
            "anybody else. No credential and no address is one.",
        ),
        CollectionRoute(
            contract=ContractName.MANAGEMENT, collection="doctrine-layers",
            stable_name="doctrine_layers", item_name="doctrine layer",
            summary="Tell which version of each layer of her doctrine runs.",
            item_type=DoctrineLayerItem, callers=callers, list_handler=_layers,
            description="Her character, law and practice by the version that runs, and nothing "
            "of what they say; for whoever may manage settings, and nothing found for anybody "
            "else. The answer is not complete where her last start recorded none.",
        ),
        CollectionRoute(
            contract=ContractName.MANAGEMENT, collection="configuration-changes",
            stable_name="configuration_changes", item_name="configuration change",
            summary="List what was changed of how Nora is set up.",
            item_type=ConfigurationChangeItem, callers=callers, list_handler=_changes, paged=True,
            item_handler=_one_change,
            description="What was changed, when, by whom and how it ended, the latest first: "
            "settings and prices, from what to what, for whoever may manage settings, and "
            "connections, without a credential or an account, for whoever may manage credentials. "
            "Nothing tells that there are changes the caller may not read, and to who may read "
            "none it is nothing found. What was refused at once is not here.",
        ),
    )
