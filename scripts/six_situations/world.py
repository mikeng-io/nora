"""A story in a private database of its own, written through Nora's own write paths.

Messages go through the record store, positions through the store of positions, stays, workplaces
and meetings through the analytics that works them out, and notes through admission, each at its
time. So what Nora reads is what a unit with this story would hold.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import sqlalchemy as sa
from aiohttp import web
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine

from evals.subject_config import build
from nora.agent.egress import LeakGuard
from nora.analytics.composition import build_rollup
from nora.app.wake_rooms import WakeRoomSlots
from nora.doctrine.loader import Doctrine
from nora.domain.identity import room_handle
from nora.domain.lineage import room_key
from nora.domain.media import MediaBlob
from nora.domain.models import DeliveryStatus, EditTarget, NormalizedMessage, Touch
from nora.domain.ports import PlaceArea, Roster
from nora.domain.presence import PresenceFix, WireState
from nora.infra.sql import create_sql_engine
from nora.infra.sql.cognitive_graph_store import pointer_id
from nora.infra.sql.geocode_cache import SqlGeocodeCacheStore
from nora.infra.sql.media_descriptions import SqlMediaDescriptionStore
from nora.infra.sql.migrations_runner import run_migrations
from nora.infra.sql.presence import PresenceStore
from nora.infra.sql.room_roster import SqlRoomRosterStore
from nora.infra.sql.schema import MESSAGES
from nora.infra.sql.source_health import SqlSourceHealthLog
from nora.memory import WakeClosed, wire
from nora.memory.app.admission import Stored
from nora.memory.domain.admission import Refusal
from nora.memory.domain.admission_proposals import CreateClaim, Link, PassContext, Scope
from nora.memory.domain.intention_operations import parse_intention_operation
from nora.platform.bridge.service import ActionReply
from nora.subject import Subject, SubjectSpec, obtain
from nora.subject.embedder_dependency import EmbedderDependency
from nora.subject.environment import IsolatedServices
from nora.subject.model_gateway import ModelGateway
from nora.subject.obtain import SemanticClock, build_config
from nora.subject.platform_bridge import signal_bridge
from nora.testing.chat_completions import completion

from .story import REACTS, SHOWS, Note, Story, Talk, Word

ROOT = Path(__file__).resolve().parents[2]
UNIT = "invented"
CIRCLE = "invented-circle"
#: How often the positions are asked for, and how often a still phone tells its own again.
_POLL, _STILL = timedelta(minutes=10), timedelta(minutes=30)
#: What a run without a deployment's own config is composed from.
STATED = """\
identity_file = "identity.toml"
policy_file = "policy.toml"
[llm]
model = "nora"
base_url = "http://llm.invented:11434/v1"
reasoning_effort = "low"
[doctrine]
language_hint = "yue-Hant-HK"
[engagement.trigger]
enabled = false
[platforms.signal]
base_url = "http://signal-bridge.invented:18090"
mode = "bridge"
[dreamer]
model = "nora-reflection"
[store]
prune_enabled = false
"""


@dataclass(frozen=True)
class Place:
    """Where a run happens: the private server, the embedder and what the subject is made from."""

    postgres: str
    embedder: str
    workdir: Path
    config: Path | None = None
    #: What a reflection is told instead of `passes/wake.md`, or a directory in place of all of it.
    prompt: Path | None = None

    def database(self, name: str) -> str:
        return make_url(self.postgres).set(database=name).render_as_string(hide_password=False)

    def template(self) -> Path:
        if self.config is not None:
            return self.config
        target = self.workdir / "config.stated.toml"
        example = (ROOT / "config.example.toml").read_text(encoding="utf-8")
        target.write_text(build(example, STATED), encoding="utf-8")
        return target


    def instructions(self) -> Path | None:
        """The reflection's instructions with the other text in its place."""
        if self.prompt is None or self.prompt.is_dir():
            return self.prompt
        text = self.prompt.read_bytes()
        target = self.workdir / f"instructions-{hashlib.sha256(text).hexdigest()[:12]}"
        shutil.copytree(ROOT / "nora/prompts/reflection", target, dirs_exist_ok=True)
        (target / "passes/wake.md").write_bytes(text)
        return target


async def _on_server(place: Place, *statements: str) -> None:
    engine = create_sql_engine(place.postgres)
    try:
        async with engine.connect() as opened:
            conn = await opened.execution_options(isolation_level="AUTOCOMMIT")
            for statement in statements:
                await conn.execute(sa.text(statement))
    finally:
        await engine.dispose()


#: A story's database lives in the story's time. Nora reads each row as it stood at a time, from
#: when the database itself says that it was written, and that would be today. Made before the
#: tables, so that what they are made with takes these for the functions of the same name.
_STORY_TIME = """
CREATE FUNCTION public.{name}() RETURNS timestamptz LANGUAGE sql {kind} AS $$
SELECT coalesce(nullif(current_setting('nora.subject_clock', true), '')::timestamptz,
                pg_catalog.{name}()) $$"""


async def _story_database(place: Place, name: str) -> None:
    await drop(place, name)
    await _on_server(place, f'CREATE DATABASE "{name}"',
                     f'ALTER DATABASE "{name}" SET search_path = public, pg_catalog')
    engine = create_sql_engine(place.database(name))
    try:
        async with engine.begin() as conn:
            for function, kind in (("now", "STABLE"), ("clock_timestamp", "VOLATILE")):
                await conn.exec_driver_sql(_STORY_TIME.format(name=function, kind=kind))
        run_migrations(place.database(name))
        async with engine.begin() as conn:
            # The keeper of each row's history names its own search path.
            await conn.exec_driver_sql(
                "ALTER FUNCTION public.nora_row_history() SET search_path = public, pg_catalog")
    finally:
        await engine.dispose()


async def exists(place: Place, name: str) -> bool:
    engine = create_sql_engine(place.postgres)
    try:
        async with engine.connect() as conn:
            return bool(await conn.scalar(
                sa.text("SELECT 1 FROM pg_database WHERE datname = :name"), {"name": name}))
    finally:
        await engine.dispose()


async def drop(place: Place, name: str) -> None:
    await _on_server(place, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


async def keep(place: Place, name: str, as_: str) -> None:
    await drop(place, as_)
    await _on_server(place, f'ALTER DATABASE "{name}" RENAME TO "{as_}"')


async def copy(place: Place, source: str, target: str) -> None:
    await drop(place, target)
    await _on_server(place, f'CREATE DATABASE "{target}" TEMPLATE "{source}"',
                     f'ALTER DATABASE "{target}" SET search_path = public, pg_catalog')


def _number(story: Story, person: str) -> str:
    """Too short to be anybody's."""
    return f"+85211{story.people.index(person) + 1}"


def room_id(room: str) -> str:
    return f"group-{room}"


def _identity(story: Story) -> str:
    located = "" if story.whereabouts is None else (
        '[[persons.{id}.life360]]\nlabel = "invented"\nmember_id = "member-{id}"\n'
        f'circle_id = "{CIRCLE}"\n')
    return "\n".join(
        f'[persons.{who.lower()}]\nname = "{who}"\n'
        f'[[persons.{who.lower()}.signal]]\nphone = "{_number(story, who)}"\n'
        + located.format(id=who.lower()) for who in story.people)


def _policy(story: Story) -> str:
    rooms = [(
        f'[[conversations]]\nplatform = "signal"\nid = "{room_id(room)}"\nlabel = "{label}"\n'
        f'persons = {json.dumps([who.lower() for who in story.members(room)])}\n'
        f'unit = "{UNIT}"\n'
        f'location = {"true" if story.whereabouts else "false"}\n'
        f'home_room = {"true" if number == 0 else "false"}\nproactive = true\n')
        for number, (room, label) in enumerate(story.rooms.items())]
    return 'default = "deny"\n' + "".join(rooms)


def saying(words: Callable[[], str]) -> web.Application:
    """A stand-in for the model that only says these words, sent as a message where it may."""
    application = web.Application()

    async def respond(request: web.Request) -> web.StreamResponse:
        body, text = await request.json(), words()
        said = completion(body["model"], text, stream=True)["response"]
        tools = {tool["function"]["name"] for tool in body.get("tools", ())}
        if "message_send" in tools:
            said["chunks"][0]["choices"][0]["delta"] = {"role": "assistant", "tool_calls": [{
                "index": 0, "id": "dry", "type": "function", "function": {
                    "name": "message_send", "arguments": json.dumps({"text": text})}}]}
            said["chunks"][1]["choices"][0]["finish_reason"] = "tool_calls"
        stream = web.StreamResponse(headers=said["headers"])
        await stream.prepare(request)
        for chunk in said["chunks"]:
            await stream.write(f"data: {json.dumps(chunk)}\n\n".encode())
        await stream.write(b"data: [DONE]\n\n")
        return stream

    application.router.add_post("/v1/chat/completions", respond)
    return application


@asynccontextmanager
async def subject(
    place: Place, story: Story, database: str, clock: SemanticClock, workdir: Path,
    *, model: web.Application | None = None,
    gateway: Callable[[Any], ModelGateway] | None = None,
) -> AsyncIterator[Subject]:
    """Nora as she is deployed, over one database, with a made-up Signal and `model`."""
    url = place.database(database)
    spec = SubjectSpec(
        database_url=url, workdir=workdir, config=place.template(),
        room=("signal", room_id(story.asked_in or next(iter(story.rooms)))),
        identity=_identity(story), policy=_policy(story), semantic_clock=clock,
        overrides={
            "platforms.signal.enabled": True, "platforms.signal.mode": "bridge",
            "memory.index.embed": True, "memory.index.embedder_url": place.embedder,
            # What a deployment has switched on and a story has no use for.
            "identity.backend": "file", "computer.enabled": False, "otp.enabled": False,
            "heartbeat.enabled": False, "obs.metrics.port": 0,
        })
    cfg = build_config(spec)
    others: dict[str, object] = {f"platforms.{name}.enabled": False
              for name, platform in cfg.platforms if platform.enabled and name != "signal"}
    if story.whereabouts is not None:
        others["analytics.enabled"] = True
    if (told := place.instructions()) is not None:
        others["dreamer.dir"] = str(told.resolve())
    spec = replace(spec, overrides={**(spec.overrides or {}), **others})

    async def sent(_action: Mapping[str, Any]) -> ActionReply:
        return ActionReply("confirmed", platform_ref=uuid.uuid4().hex,
                           platform_ms=int(clock().timestamp() * 1000) + 1)

    bridge = signal_bridge(lambda: [
        {"id": room_id(room),
         "members": [{"number": _number(story, who)} for who in story.members(room)]}
        for room in story.rooms], reply=sent).app()
    applications = {"platforms.signal.base_url": bridge}
    if gateway is None:
        # Without one nobody may ask: the story is written without a model.
        served = model or web.Application()
        applications |= {"llm.base_url": served, **{
            f"providers.{name}.base_url": served for name in cfg.providers}}
    # Nothing here listens to a bridge, so no Redis is ever asked; its address only has to be set.
    names = [cfg.bridges.redis_url_env, *(p.credential_env for _, p in cfg.platforms)]
    if gateway is None:
        names.append(cfg.llm.api_key_env)
    given = {name: uuid.uuid4().hex for name in names if name and not os.environ.get(name)}
    given[cfg.bridges.redis_url_env] = "redis://127.0.0.1:1/0"
    loopback = urlsplit(place.embedder).hostname in ("127.0.0.1", "localhost")
    os.environ.update(given)
    try:
        async with IsolatedServices(
            database_url=url, applications=applications,
            model_gateway=gateway(cfg) if gateway else None,
            embedder=EmbedderDependency.configured(cfg.memory.index, live=not loopback),
        ) as environment:
            nora = await obtain(replace(spec, environment=environment))
            engine = nora.deps.record_store._engine
            # As at each start of Nora: its own entry, the unit's, the rooms' and the people's.
            registration = engine.sync_engine.get_execution_options()["item_registration"]
            async with engine.begin() as conn:
                await registration.scope.register_pointers_in(conn)
            yield nora
    finally:
        for name in given:
            os.environ.pop(name, None)


def _ms(at: datetime) -> int:
    return int(at.timestamp() * 1000)


def _reflecting() -> PassContext:
    return PassContext(UNIT, None, False, "wake", "reflection", f"pass:{uuid.uuid4().hex}", "",
                       "invented", "", "", "", "", "", "")


class _Writer:
    """Writes one story at its own times."""

    def __init__(self, subject: Subject, clock: SemanticClock, story: Story) -> None:
        self._subject, self._clock, self._story = subject, clock, story
        self.engine: AsyncEngine = subject.deps.record_store._engine
        registration = self.engine.sync_engine.get_execution_options()["item_registration"]
        self._positions = PresenceStore(self.engine, registration=registration)
        self._health = SqlSourceHealthLog(
            self.engine, registration=registration, clock=lambda: clock().timestamp())
        self._told: dict[str, tuple[Any, datetime]] = {}
        self._plans: dict[datetime, str] = {}
        #: What the stand-in for a model says next.
        self.words = ""
        self._rollup = (None if story.whereabouts is None
                        else build_rollup(subject.cfg, engine=self.engine).runner)
        deps = subject.deps
        self._admission = wire.admission(
            self.engine, deps.persons, deps.config_reload.policy,
            LeakGuard(Doctrine((), "", "", "invented", "", 0), "invented-canary"),
            content_checks=False, access=deps.access,
            room_slots=WakeRoomSlots(deps.config_reload.policy, deps.slots),
        )

    async def ground(self) -> None:
        """Who is in each room, as the first look at it records, and the areas of the places, as
        the geocoder answers them."""
        if self._story.whereabouts is not None:
            for place in self._story.whereabouts.places.values():
                await SqlGeocodeCacheStore(self.engine).put(
                    lat_rounded=place.lat, lng_rounded=place.lng, address=place.address,
                    area=PlaceArea(district=place.district, city="香港"))
        for room in self._story.rooms:
            await SqlRoomRosterStore(self.engine).record(
                platform="signal", conversation_id=room_id(room), observed_at=self._clock(),
                roster=Roster(available=True, members=tuple(
                    frozenset({_number(self._story, who)}) for who in self._story.members(room))))

    async def say(self, talk: Talk) -> tuple[str, ...]:
        """Record what was said; answer the graph ids of its messages."""
        rows = []
        for number, (who, words) in enumerate(talk.lines):
            if words.startswith(REACTS):
                await self._react(talk, who, words.removeprefix(REACTS), number)
                continue
            blobs: tuple[MediaBlob, ...] = ()
            if words.startswith(SHOWS):
                shows, words = words.removeprefix(SHOWS), ""
                blobs = (MediaBlob(hashlib.sha256(shows.encode()).hexdigest(), "image/jpeg", 1),)
                await SqlMediaDescriptionStore(self.engine).remember(
                    platform="signal", token="", blob=blobs[0], description=shows,
                    model="invented")
            rows.append(await self._subject.deps.record_store.append(
                message=NormalizedMessage(
                    platform="signal", conversation_id=room_id(talk.room),
                    conversation_type="group", sender_id=_number(self._story, who),
                    sender_name=who, body=words, raw={}, media_blobs=blobs,
                    timestamp=_ms(talk.at) + number * 40_000,
                ),
                person_id=who.lower(), delivery_status=DeliveryStatus.PENDING,
            ))
        async with self.engine.connect() as conn:
            found = {row.id: row.graph_id for row in await conn.execute(
                sa.select(MESSAGES.c.id, MESSAGES.c.graph_id).where(MESSAGES.c.id.in_(rows)))}
        return tuple(found[row] for row in rows)

    async def _react(self, talk: Talk, who: str, emoji: str, number: int) -> None:
        async with self.engine.connect() as conn:
            last = (await conn.execute(sa.select(MESSAGES.c.id, MESSAGES.c.ts).where(
                MESSAGES.c.is_nora == 1, MESSAGES.c.conversation_id == room_id(talk.room),
            ).order_by(MESSAGES.c.ts.desc()).limit(1))).one()
        await self._subject.deps.record_store.append_reaction(
            message_id=last.id, person_id=who.lower(), message=NormalizedMessage(
                platform="signal", conversation_id=room_id(talk.room), conversation_type="group",
                sender_id=_number(self._story, who), sender_name=who, body="", raw={},
                timestamp=_ms(talk.at) + number * 40_000, touch=Touch(
                    kind="reaction", target=EditTarget(sent_ts=last.ts), emoji=emoji)))

    async def look(self) -> None:
        """One look of Nora's at what is due and at what has met or missed its end."""
        observe = self._subject.deps.graph_observe
        if observe is None or not await observe.tick(UNIT):
            raise RuntimeError(f"{self._story.id}: Nora could not look at what is due")

    async def plan(self, word: Word, about: tuple[str, ...]) -> None:
        """Open the intention as a reflection does, with what a reflection writes for it."""
        room = room_handle(room_key("signal", room_id(word.room)))
        self._plans[word.at] = await self._commit({
            "op": "open", "form": "achieve", "content": word.means, "owner": "nora",
            "owed_to": word.to.lower(), "delivery": "choose_moment",
            "rooms": [room], "citations": list(about),
            "trigger": {
                "kind": "time", "at": word.at.isoformat(), "zone": str(word.at.tzinfo)},
            "deadline": word.until.isoformat(), "condition": {
                "form": "identity_event", "value": {
                    "identity_id": word.to.lower(), "platform": "signal", "room": room}},
        }, about)

    async def end(self, word: Word, how: str, answer: str) -> None:
        """What a reflection does with an answer: only that ends a plan by it."""
        plan = self._plans[word.at]
        await self._commit({"op": how, "base": plan, **(
            {"closing_evidence": answer} if how == "close" else {"citations": [answer]})},
            (answer, plan))

    async def _commit(self, operation: dict[str, Any], shown: tuple[str, ...]) -> str:
        context = _reflecting()
        meant: Any = parse_intention_operation(operation, context)
        if isinstance(meant, Refusal):
            raise RuntimeError(f"{self._story.id}: {operation['op']} was refused: {meant}")
        return await self.propose(meant, shown, context)

    async def propose(self, meant: Any, shown: tuple[str, ...],
                      context: PassContext | None = None) -> str:
        """Hand a change to admission as a reflection does; answer the id of what is stored."""
        [stored] = (await self._admission.admit(
            (meant,), context or _reflecting(), shown)).outcomes
        if not isinstance(stored, Stored):
            raise RuntimeError(f"{self._story.id}: {meant} was refused: {stored}")
        return stored.id

    async def speak(self, word: Word) -> None:
        """Nora's own poller finds the word due and sends it."""
        self.words = word.says
        await self.look()
        await self._subject.deps.proactive_poller.poll()
        await self.look()
        async with self.engine.connect() as conn:
            said = await conn.scalar(sa.select(MESSAGES.c.body).where(
                MESSAGES.c.is_nora == 1).order_by(MESSAGES.c.ts.desc()).limit(1))
        if said != word.says:
            raise RuntimeError(f"{self._story.id}: Nora did not say: {word.says}")

    async def note(self, note: Note, said: tuple[str, ...]) -> None:
        held, scope = f"claim:{uuid.uuid4().hex}", Scope(UNIT, exposure=None)
        person = pointer_id(UNIT, "identity", note.about.lower())
        known: dict[str, Any] = {
            "basis": "inferred", "reasoning": "deduced", "confidence": "high"}
        await self.propose(CreateClaim(
            id=held, content=note.text, part=note.part, title=note.title, scope=scope,
            citations=said, links=(Link(type="about", source=held, target=person, **known),),
            **known), (*said, person))

    async def positions(self) -> None:
        """One poll of everybody's position: told when somebody moved, and now and then."""
        now, where = self._clock(), self._story.whereabouts
        if where is None:
            return
        for source, scope, outcome in (("presence", CIRCLE, "ok"), ("signal", "", "up")):
            await self._health.record(source=source, scope=scope, event="poll", outcome=outcome,
                                      at_ms=_ms(now))
        for who in self._story.people:
            place = where.at(who, now)
            before = self._told.get(who)
            if before is not None and before[0] == place and now - before[1] < _STILL:
                continue
            if before is None:
                await self._positions.record_member_state(
                    circle_id=CIRCLE, person_id=who.lower(), state="live", at_ms=_ms(now))
            on_the_way = before is not None and before[0] != place
            lat, lng = place.lat, place.lng
            if on_the_way and before is not None:
                lat, lng = (lat + before[0].lat) / 2, (lng + before[0].lng) / 2
            await self._positions.record_fix(fix=PresenceFix(
                CIRCLE, who.lower(), _ms(now), lat, lng, WireState.LIVE, _ms(now),
                accuracy_m=10.0, is_driving=on_the_way,
                address=None if on_the_way else place.address))
            # The next poll tells the place itself, after the one on the way.
            self._told[who] = (place, now - _STILL if on_the_way else now)

    async def work_out(self) -> None:
        """What production's analytics makes of the positions: stays, workplaces, meetings."""
        if self._rollup is None:
            return
        through = _ms(self._clock())
        report = await self._rollup.run(
            build_id=await self._rollup.ensure_build(through_ms=through), through_ms=through)
        if report.failed:
            raise RuntimeError(f"{self._story.id}: places were not worked out: {report.failed}")

    @property
    def _claims(self) -> tuple[Any, Any]:
        poller: Any = self._subject.deps.wake_poller
        if poller is None:
            raise RuntimeError("the subject has no wake poller")
        return poller._store, poller._admission

    async def due(self) -> bool:
        """Whether Nora's own poller would start a reflection now."""
        store, policy = self._claims
        at = await store.next_look(UNIT, self._clock(), policy, timedelta(hours=1))
        return at is not None and at <= self._clock()

    async def nothing_noted(self) -> None:
        """A reflection that ended without a change: what it was given is settled."""
        store, policy = self._claims
        for group in (await store.groups(self._clock(), policy))[0]:
            if (claim := await store.claim(group, self._clock(), policy)) is not None:
                await store.settle(claim, WakeClosed(), self._clock())


async def counts(engine: AsyncEngine) -> dict[str, int]:
    """What the graph holds, and how much of it has a vector."""
    held = {
        "talks": "graph_exchange WHERE state = 'live'",
        "pictures": "media_item WHERE state = 'live'",
        "stays": "presence_stays WHERE state = 'live'",
        "together": "rollup_colocation WHERE state = 'live'",
        "outings": "rollup_outing WHERE state = 'live'",
        "notes": "claim WHERE state = 'live'",
        "texts": "graph_search WHERE table_name <> 'media_item'",
        "vectors": "graph_search WHERE embedding IS NOT NULL",
    }
    async with engine.connect() as conn:
        return {name: int(await conn.scalar(sa.text(f"SELECT count(*) FROM {rows}")) or 0)  # noqa: S608 - the statements above
                for name, rows in held.items()}


async def _until_due(writer: _Writer, clock: SemanticClock, story: Story) -> None:
    """Life goes on until Nora's own poller would start a reflection."""
    for step in range(1, 26 * 6 + 1):
        clock.advance(_POLL)
        await writer.positions()
        if step % 3 == 0:
            await writer.work_out()
        if await writer.due():
            return
    raise RuntimeError(f"{story.id}: no reflection was due within a day of it")


async def build_world(
    place: Place, story: Story, database: str, base: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Write the story into a new database, or on into a copy of the world `base`; answer when it
    stopped and what it holds."""
    if base is None:
        await _story_database(place, database)
    else:
        await copy(place, base["database"], database)
    began = story.begins if base is None else datetime.fromisoformat(base["at"])
    clock = SemanticClock(began, stepped=True)
    writers: list[_Writer] = []
    async with subject(place, story, database, clock, place.workdir / database,
                       model=saying(lambda: writers[0].words) if story.words else None) as nora:
        writers.append(writer := _Writer(nora, clock, story))
        if base is None:
            await writer.ground()

        told: dict[datetime, tuple[str, ...]] = {}

        async def tell(talk: Talk) -> None:
            told[talk.at] = said = await writer.say(talk)
            if talk.note is not None:
                await writer.note(talk.note, said)
            if story.words:
                await writer.look()

        async def plan(word: Word) -> None:
            await writer.plan(word, told[word.of])

        async def end(word: Word, how: str, answer: datetime) -> None:
            talk = next(talk for talk in story.talks if talk.at == answer)
            said = [who for who, words in talk.lines if not words.startswith(REACTS)]
            await writer.end(word, how, told[answer][said.index(word.to)])

        # The rest of a talk follows at its own times within the minutes after it began.
        events: list[tuple[datetime, Callable[[], Awaitable[None]]]] = [
            (talk.at + timedelta(seconds=40 * len(talk.lines)), partial(tell, talk))
            for talk in story.talks]
        for word in story.words:
            events += [(word.planned, partial(plan, word)), (word.at, partial(writer.speak, word)),
                       (word.until + timedelta(minutes=1), writer.look)]
            if word.ended is not None:
                how, answer = word.ended
                events.append((answer + timedelta(minutes=20), partial(end, word, how, answer)))
        at = began
        while story.whereabouts is not None and at <= story.ends:
            events.append((at, writer.positions))
            at += _POLL
        if story.settled is not None:
            # In a world that goes on, what the last story ended with is settled first.
            at = began + (timedelta(days=1) if base is None else _POLL)
            while at < story.settled:
                # Weekly at first and daily in the last week, for the sake of time: a stay that
                # was worked out later is the same stay.
                if at.weekday() == 0 or story.settled - at < timedelta(days=7):
                    events.append((at, writer.work_out))
                events.append((at + timedelta(minutes=1), writer.nothing_noted))
                at += timedelta(days=1)
            events += [(story.settled, writer.work_out), (story.settled, writer.nothing_noted),
                       (story.ends, writer.work_out)]
        for at, happens in sorted(events, key=lambda event: event[0]):
            clock.advance_to(at)
            await happens()
        clock.advance_to(story.ends)
        if story.settled is not None and not await writer.due():
            await _until_due(writer, clock, story)
        worker = nora.deps.memory_embed
        if worker is None:
            raise RuntimeError("the subject has no embedding worker")
        while await worker.run_once():
            pass
        held = await counts(writer.engine)
    if held["vectors"] < held["texts"]:
        raise RuntimeError(f"{database}: only {held['vectors']} of {held['texts']} vectors")
    return {"at": clock().isoformat(), "counts": held}
