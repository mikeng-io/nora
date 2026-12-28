from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any

from nora.agent import no_model
from nora.app.given_keys import OutsideCustody
from nora.app.known_services import answering_provider
from nora.app.runtime import BackgroundTasks
from nora.config_reload import POLL_SECONDS
from nora.domain.connections import model_service
from nora.domain.model_answers import ModelAnswers
from nora.engagement.slots import ConversationSlots
from nora.infra.sql.registry_rows import SqlRegistryRecord
from nora.infra.sql.resource_registry import SqlResourceRegistryStore
from nora.infra.sql.room_holds import SqlRoomHolds
from nora.infra.sql.tag_debounce import SqlTagDebounceStore
from nora.obs.health import LLMState
from nora.people import RegistryFollower
from nora.platform.discord.bridge_control import BridgeChannelDirectory
from nora.policy import Policy
from nora.tag import Debounce

"""Runtime-support wiring steps: tasks and slots."""

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class TasksWiring:
    background: Any
    debounce: Any
    llm_state: Any
    model_answers: ModelAnswers


async def tasks(
    cfg: Any, channel_directory: Any, engine: Any, reload_files: Any,
    owner: Any = None, loops: bool = True, custody: OutsideCustody | None = None,
)-> TasksWiring:


    llm_state = LLMState()
    background = BackgroundTasks(loops=loops)
    if owner is not None:
        # Owned before the first spawn — a failing `hydrate` below must
        # still cancel what is already running.
        owner.own_background(background)
    if reload_files.discovered_rooms is not None:
        store = SqlResourceRegistryStore(engine, reload_files.discovered_rooms)
        await store.hydrate()
        background.loop(_persist_discovered_rooms(reload_files.policy, store))
    if engine.get_execution_options().get("semantic_clock") is None:  # a replay follows nothing
        reload_files.after = RegistryFollower(
            SqlRegistryRecord(engine), lambda: reload_files.policy.current,
            reload_files.discovered_rooms)
        await reload_files.follow()  # before the first pass, whose entry names its room
    background.loop(reload_files.run())
    if isinstance(channel_directory, BridgeChannelDirectory):
        # The bridge-mode directory's TTL snapshot only stays live while
        # its refresh loop runs — a real registered loop, not lazy reads.
        background.loop(channel_directory.run())
    # Persist the limiter window so recreation cannot admit an immediate duplicate.
    clock = engine.get_execution_options().get("semantic_clock")
    debounce = Debounce(
        cfg.engagement.trigger.min_interval_seconds,
        store=SqlTagDebounceStore(engine),
        spawn=background.spawn,
        **({"clock": lambda: clock().timestamp()} if clock is not None else {}),
    )
    # ONCE, here, before any adapter is listening — `allow` cannot do it for
    # itself. It also prunes the rows whose window has already elapsed, which
    # is what bounds the table without a sweep loop of its own.
    await debounce.hydrate()
    return TasksWiring(background=background, debounce=debounce, llm_state=llm_state,
                       model_answers=_model_answers(cfg, custody))


def _model_answers(cfg: Any, custody: OutsideCustody | None) -> ModelAnswers:
    address, key, _ = cfg.endpoint("tag")
    has_model = address != no_model.ADDRESS
    if custody is None or isinstance(key, str):  # the host's file has it, until the next start
        return ModelAnswers(has_model=has_model)
    service = model_service(answering_provider(cfg))
    return ModelAnswers(has_model=has_model, key=lambda: custody.keyring.version(service))


async def _persist_discovered_rooms(
    policy: Policy, store: SqlResourceRegistryStore,
) -> None:
    try:
        while True:
            try:
                policy.registry.refresh()
                await store.flush()
            except Exception as exc:  # noqa: BLE001 - keep retrying unexpected write failures.
                log.warning("resource registry background write failed (%s)", type(exc).__name__)
            await asyncio.sleep(POLL_SECONDS)
    finally:
        try:
            policy.registry.refresh()
        finally:
            await store.flush()


@dataclass(frozen=True)
class SlotsWiring:
    slots: Any


def build_slots(background: Any, cfg: Any, policy: Any, engine: Any) -> SlotsWiring:

    # One slot per room, held in Postgres so every speaking path in every process shares it.
    slots = ConversationSlots(
        maxlen=cfg.engagement.queue.max_depth, spawn=background.spawn, policy=policy,
        holds=SqlRoomHolds(engine),
    )
    return SlotsWiring(slots=slots)
