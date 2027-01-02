"""The main process's part of live calls, wired: the live pass over what called passes use, and
recognition where a call has it (docs/design/voice/live-call.md)."""

from __future__ import annotations

import functools
import importlib
from typing import Any
from urllib.parse import unquote
from zoneinfo import ZoneInfo

import nora.calls as calls_area
import nora.conversation as conversation_area
from nora.app.bridge_obligations import enqueue_portal_turn
from nora.app.composition_recognition import face_references
from nora.domain.in_view import may_mean
from nora.domain.management import Scope, ScopeKind
from nora.infra.sql.bridge_store import SqlBridgeStore


async def member_called(access: Any, unit: str, name: str) -> bool:
    """Whether a member of the unit may be meant by a name, the one the unit calls them by
    included."""
    for ref in await access.person_refs():
        if unit not in await access.member_units(ref.person_id):
            continue  # asked first, so another unit's names change nothing here
        here = await access.person_ref(ref.person_id, scope=Scope(ScopeKind.UNIT, unit))
        names = {ref.name, *ref.aliases, *((here.name, *here.aliases) if here else ())}
        if any(may_mean(name, called) for called in names):
            return True
    return False


def build_live_passes(
    cfg: Any, *, access: Any, policy: Any, assembler: Any, graph: Any, registry: Any,
    doctrine: Any, records: Any, engine: Any, metrics: Any,
) -> Any:
    """The private door's line for live calls, which nobody may open while they are off."""
    settings = cfg.live_call

    async def may_write(person_id: str) -> bool:
        unit = policy.registry.primary_unit()
        if unit is None:
            raise LookupError("no unit holds a portal room")
        return bool(await conversation_area.holds_direct(access, unquote(unit.key), person_id))

    async def name_of(person_id: str) -> str | None:
        person = await access.person(person_id)
        return person.display_name if person else None

    return calls_area.wire.passes(
        settings, engine=engine, access=access, policy=policy, records=records, metrics=metrics,
        owe=functools.partial(enqueue_portal_turn, store=SqlBridgeStore(engine)),
        may_write=may_write,
        watching=importlib.import_module("nora.media").wire.live_views(
            cfg.media.recognition, references=face_references(cfg, engine, access),
            name_of=name_of, member_called=functools.partial(member_called, access),
        ) if settings.enabled and settings.recognition else None,
        assembler=assembler, graph=graph, registry=registry, doctrine=doctrine,
        canary=cfg.doctrine.canary, display_name=cfg.doctrine.display_name,
        context_window=cfg.store.context_window, zone=ZoneInfo(cfg.cognition.timezone))
