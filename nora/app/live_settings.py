"""The settings in the running Nora: what holds now, and the loop that carries out what was asked at
the public door and takes up what counts at once."""

from __future__ import annotations

import asyncio
import functools
import hashlib
import logging
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from sqlalchemy.exc import SQLAlchemyError

from nora.app.settings import Change, SettingRefusedError, change_settings
from nora.app.settings_api import manages_settings
from nora.app.status_api import ByManagement, refused_to_manage
from nora.config.settings import SETTINGS, build, read_file
from nora.domain.api import Caller, CallerKind, OperationOutcome
from nora.domain.managed import OPERATOR_ACTOR, OperationConflictError
from nora.infra.sql.managed_operations import is_recorded
from nora.infra.sql.setting_reads import SqlSettingReads
from nora.infra.sql.setting_requests import Refusal, SettingRequest, SqlSettingRequests
from nora.people import read_by_management

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncEngine

    from nora.config import Config
    from nora.infra.sql.settings import Stored, Value

log = logging.getLogger("nora.app.live_settings")

_IDLE_SECONDS = 1.0


def _operation_id(asked: SettingRequest) -> str:
    """The person's own id for it, told apart from everybody else's and naming nobody."""
    return "setting:" + hashlib.sha256(f"{asked.person_id}\n{asked.id}".encode()).hexdigest()


class LiveSettings:
    """What each declared setting is in this process. One that counts at once is asked for here
    each time; every other keeps the value the process started with."""

    def __init__(self, cfg: Config, config_path: Path) -> None:
        self._path = config_path
        #: Whether they are in the database, and so change while this process runs.
        self.changes = cfg.settings.source == "database"
        self._now = {name: setting.of(cfg) for name, setting in SETTINGS.items()}
        self.at_start: Mapping[str, Value | None] = MappingProxyType(dict(self._now))
        #: Set once somebody gave a Nora who runs without a model her first one: she starts again.
        self.start_again = asyncio.Event()

    def value_of(self, name: str) -> Any:
        return self._now[name]

    def take_up(self, cfg: Config) -> None:
        for name, setting in SETTINGS.items():
            if setting.applies == "at_once":
                self._now[name] = setting.of(cfg)
        if cfg.llm.model and not self.at_start["llm.model"]:
            self.start_again.set()

    def loop(self, engine: AsyncEngine, managed: Any) -> SettingsLoop:
        """What keeps them. `managed` is None where people are in a file: only the
        operator can ask then."""
        return SettingsLoop(engine, self._path, self, by_management=None if managed is None else (
            functools.partial(read_by_management, topology=managed.topology,
                              authority=managed.authority, manages=manages_settings)))


class SettingsLoop:
    """Carries out one request at a time, and reads the settings again after each and every second.
    While they cannot be read, the last read holds."""

    def __init__(
        self, engine: AsyncEngine, config_path: Path, live: LiveSettings, *,
        by_management: ByManagement | None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._engine, self._path, self._live = engine, config_path, live
        self._by_management, self._sleep = by_management, sleep
        self._requests, self._reads = SqlSettingRequests(engine), SqlSettingReads(engine)
        self._taken_up: Stored | None = None
        self._failing = ""

    async def run(self) -> None:
        while True:
            try:
                busy = await self.once()
            except Exception as exc:  # noqa: BLE001 — whatever it is, the next look has its turn
                failed, busy = type(exc).__name__, False
                if failed != self._failing:  # once, however long it lasts
                    log.warning("the settings cannot be kept up (%s): the last read holds", failed)
                self._failing = failed
            else:
                self._failing = ""
            if not busy:
                await self._sleep(_IDLE_SECONDS)

    async def once(self) -> bool:
        """Carry out the request that waits, and take up what is set. False when none waited."""
        asked = await self._requests.take_request()
        if asked is not None:
            await self._carry_out(asked)
        stored, _ = await self._reads.settings_now()
        if stored != self._taken_up:
            self._live.take_up(await asyncio.to_thread(self._built, stored))
            self._taken_up = stored
        return asked is not None

    def _built(self, stored: Stored) -> Config:
        return build(
            read_file(self._path), self._path.parent, stored,
            may_lack_model=not self._live.at_start["llm.model"]).config

    async def _refused(self, asked: SettingRequest) -> OperationOutcome | None:
        if asked.person_id == OPERATOR_ACTOR:  # theirs by their credential, not by a statement
            return None
        if self._by_management is None:
            return OperationOutcome.DENIED
        return await refused_to_manage(
            Caller(kind=CallerKind.PERSON, person_id=asked.person_id), self._by_management)

    async def _carry_out(self, asked: SettingRequest) -> None:
        operation_id = _operation_id(asked)
        if await is_recorded(self._engine, operation_id):  # done, and the answer was not written
            await self._requests.answer_request(asked, "complete")
            return
        if asked.late:
            await self._requests.answer_request(asked, "undone")
            return
        # The door asked before it recorded this; it is asked again where the effect applies.
        refused = await self._refused(asked)
        if refused is not None:
            await self._requests.answer_request(
                asked, "denied" if refused is OperationOutcome.DENIED else "undone")
            return
        try:
            await change_settings(
                self._engine, self._path, [Change(asked.name, asked.value, asked.seen)],
                operation_id=operation_id, actor=asked.person_id)
        except SettingRefusedError as exc:
            await self._requests.answer_request(asked, "refused", Refusal(
                exc.why, exc.names,
                None if exc.rule is None else {str(one): told for one, told in exc.rule.items()},
                exc.current.get(asked.name)))
        except OperationConflictError:
            await self._requests.answer_request(asked, "refused", Refusal("conflict"))
        except (SQLAlchemyError, OSError):
            raise  # it stays taken, and is tried again until it is late
        except Exception as exc:  # noqa: BLE001 — nothing was stored; the next still has its turn
            log.error("a change of %s broke (%s)", asked.name, type(exc).__name__)
            await self._requests.answer_request(asked, "undone")
        else:
            await self._requests.answer_request(asked, "complete")
