"""Run digital sources and serve the heads and timeline of given people of one unit."""

import asyncio
import logging
from collections.abc import Callable, Mapping
from contextlib import AbstractAsyncContextManager
from datetime import datetime
from typing import Any

import sqlalchemy as sa

from nora import memory
from nora.access import IdentityAccess
from nora.app.source_health import written_in_time
from nora.domain.activity import (
    MAX_GAP_MS,
    MAX_WINDOW,
    POLL_SECONDS,
    ActivitySource,
    Session,
    SourceAnswer,
    round_outcome,
)
from nora.domain.lineage import LiveRoom
from nora.domain.source_coverage import judge
from nora.infra.sql.activity import SqlActivityStore, digest, instant, reference
from nora.infra.sql.activity_schema import HEAD
from nora.infra.sql.source_coverage import coverage_rows, epoch_millis
from nora.obs.tracing import poll_span

log = logging.getLogger(__name__)
_BUDGET = memory.GraphReadBudget(128, 128, 1, 128, 128, 10)


class DigitalActivity:
    def __init__(
        self,
        store: SqlActivityStore,
        access: IdentityAccess,
        graph: Any,
        sources: tuple[ActivitySource, ...] = (),
        *,
        names: tuple[str, ...] = (),
    ):
        self._store = store
        self._access = access
        self._graph = graph
        self.sources = sources
        #: What is told of: the sources read here, or `names` where another process reads them.
        self._names = names

    async def run(self) -> None:
        async with asyncio.TaskGroup() as tasks:
            for source in self.sources:
                tasks.create_task(self._run(source))

    async def _run(self, source: ActivitySource) -> None:
        while True:
            try:
                with poll_span("activity.collect", **{"nora.activity.source": source.source}):
                    await self.collect(source)
            except Exception:
                log.exception("Digital activity collection failed for %s", source.source)
            await asyncio.sleep(POLL_SECONDS)

    async def collect(self, source: ActivitySource) -> None:
        accounts: set[str] = set()
        linked: set[str] = set()
        for ref in await self._access.person_refs():
            units = await self._store.registration.scope.known_person_units(ref.person_id)
            if units is None:
                # Not knowing who belongs here is neither «nobody to ask» nor «everybody left».
                log.warning("Digital activity not read for %s: membership unavailable",
                            source.source)
                return
            if units:
                ids = await self._access.platform_ids(source.source, ref.person_id)
                accounts.update(ids)
                linked.update(digest(source.source, account, ref.person_id) for account in ids)
        # With nobody to ask, nothing the source should do is failing.
        answers = [] if accounts else [SourceAnswer("ok")]
        try:
            await self._store.retire_unlinked(source.source, linked)
            if accounts:
                async for item in source.observations(frozenset(accounts)):
                    if isinstance(item, SourceAnswer):
                        answers.append(item)
                    elif item.source == source.source and item.account_id in accounts:
                        await self._store.record(item)
        finally:
            if outcome := round_outcome(answers):
                await written_in_time(self._store.record_source(source.source, outcome),
                                      f"activity.{source.source}")

    async def _links(self, unit: str, people: Mapping[str, str]) -> dict[tuple[str, str], set[str]]:
        links = {}
        for person in people:
            if unit not in await self._store.registration.scope.person_units(person):
                continue
            for source in self._names or tuple(read.source for read in self.sources):
                ids = await self._access.platform_ids(source, person)
                links[person, source] = {digest(source, account, person) for account in ids}
        return links

    async def _heads(
        self,
        unit: str,
        links: dict[tuple[str, str], set[str]],
        now: datetime,
    ) -> dict[str, sa.RowMapping]:
        keys = {key for accounts in links.values() for key in accounts}
        h = HEAD.c
        async with self._store.engine.connect() as conn:
            rows = await conn.execute(
                sa.select(HEAD).where(
                    h.person_id.in_({person for person, _ in links}),
                    h.account_key.in_(keys),
                    h.units.contains([unit]),
                    h.observed_at <= now,
                )
            )
            return {r["account_key"]: r for r in rows.mappings()}

    async def live(
        self,
        unit: str,
        people: Mapping[str, str],
        now: datetime,
    ) -> list[dict[str, Any]]:
        links = await self._links(unit, people)
        heads = await self._heads(unit, links, now)
        result = []
        for (person, source), keys in links.items():
            # Merge activities only where the visibility and availability agree.
            groups: dict[tuple[str, str], dict[str, Any]] = {}
            if not keys:
                result.append(
                    {"person": people[person], "source": source, "visibility": "not_linked"}
                )
            for key in sorted(keys):
                row = heads.get(key)
                fresh = row and epoch_millis(now) - epoch_millis(row["observed_at"]) <= MAX_GAP_MS
                visibility = row["visibility"] if row and fresh else "unavailable"
                availability = (
                    row["availability"] if row and visibility == "observed" else "unknown"
                )
                group = groups.setdefault(
                    (visibility, availability),
                    {
                        "person": people[person],
                        "source": source,
                        "visibility": visibility,
                    },
                )
                if not row:
                    continue
                stamp = row["observed_at"].isoformat()
                group["observed_at"] = min(stamp, group.get("observed_at", stamp))
                if visibility == "observed":
                    group["availability"] = availability
                    items = group.setdefault("activities", [])
                    for a in row["activities"]:
                        item = {"kind": a["kind"], "title": a["title"]}
                        if len(keys) > 1:
                            item["observed_at"] = stamp
                        items.append(item)
            result.extend(groups.values())
        return result

    @staticmethod
    def _session_details(
        data: Mapping[str, Any],
        active: dict[tuple[str, str, int], Session],
        now: datetime,
    ) -> dict[str, Any]:
        proof = data["coverage"]
        confirmed = datetime.fromisoformat(data["last_confirmed_at"])
        covered = proof["state"] == "covered"
        available = True
        if data.get("valid_to") is None:
            key = (proof["sources"][0][1], data["activity_key"], proof["from_ms"])
            current = active.get(key)
            available = current is not None
            if current:
                confirmed = instant(current.last)
            covered = bool(
                covered
                and current
                and not current.partial
                and epoch_millis(now) - current.last <= MAX_GAP_MS
            )
        return {
            "coverage": "covered" if covered else ("partial" if available else "unavailable"),
            "last_confirmed_at": confirmed.isoformat(),
            "end_confirmed": covered and data.get("valid_to") is not None,
        }

    async def timeline(
        self,
        unit: str,
        people: Mapping[str, str],
        now: datetime,
        platform: str,
        room: str,
        start: datetime,
        end: datetime,
        *,
        live: LiveRoom,
        historical: bool = False,
    ) -> dict[str, Any]:
        """What `people` did, as whoever is in the `room` now, by `live`, may be told of it."""
        return await self._timeline(lambda subjects: self._graph.open_audience(
            memory.ReadingRoom(platform, room, live, expected_unit=unit), subjects,
            memory.GraphReadTime(now, system_at=now if historical else None), _BUDGET,
        ), unit, people, now, start, end)

    async def page_timeline(
        self, unit: str, viewer: str, people: Mapping[str, str], now: datetime,
        start: datetime, end: datetime,
    ) -> dict[str, Any]:
        """The same as a page of `viewer` alone may tell it."""
        return await self._timeline(lambda _: self._graph.open_member(
            unit, viewer, memory.GraphReadTime(now), _BUDGET), unit, people, now, start, end)

    async def _timeline(
        self, open_: Callable[[frozenset[str]], AbstractAsyncContextManager[Any]], unit: str,
        people: Mapping[str, str], now: datetime, start: datetime, end: datetime,
    ) -> dict[str, Any]:
        links = await self._links(unit, people)
        if end - start > MAX_WINDOW:
            return {"status": "unavailable", "note": "Ask for at most seven days at a time."}
        subjects = frozenset(person for person, _ in links)
        covered_people: set[str] = set()
        window_coverage: dict[tuple[str, str], str] = {}
        coverage = []
        entries = []
        entry_keys: list[tuple[str, str]] = []
        if not subjects:
            return {"status": "unavailable", "note": "No activity source could be checked."}
        async with self._store.engine.connect() as conn:
            for (person, source), keys in links.items():
                states = []
                for key in keys:
                    proof = reference(source, key, epoch_millis(start), epoch_millis(end), now)
                    rows = await coverage_rows(conn, proof, unit=unit)
                    if judge(proof, rows).state == "covered":
                        states.append("covered")
                    elif any(
                        r.outcome == "ok" and proof.from_ms - MAX_GAP_MS <= r.at_ms <= proof.to_ms
                        for r in rows
                    ):
                        states.append("partial")
                    else:
                        states.append("unavailable")
                state = (
                    "not_linked"
                    if not states
                    else (states[0] if len(set(states)) == 1 else "partial")
                )
                if state == "covered":
                    covered_people.add(person)
                window_coverage[person, source] = state
                coverage.append({"person": people[person], "source": source, "coverage": state})
        heads = await self._heads(unit, links, now)
        active = {
            (key, digest(session.kind, session.key), session.start): session
            for key, head in heads.items()
            for session in (Session(**raw) for raw in head["sessions"])
            if session.settled
        }
        async with open_(subjects) as read:
            async for row in read.activity_rows(subjects, start, end):
                data = row.image
                if not data or data["person_id"] not in subjects:
                    continue
                entry_keys.append((data["person_id"], data["source"]))
                entries.append(
                    {
                        "person": people[data["person_id"]],
                        "source": data["source"],
                        "kind": data["activity"],
                        "title": data["title"],
                        "event": data.get("event", "session"),
                        "start": data["valid_from"],
                        "end": data.get("valid_to"),
                        **(self._session_details(data, active, now) if "event" not in data else {}),
                    }
                )
        if entries:
            supported = any(
                e.get("coverage") == "covered"
                or (
                    window_coverage.get(key) in ("covered", "partial")
                    and (
                        e.get("coverage") is None
                        or datetime.fromisoformat(e["last_confirmed_at"]) >= start
                    )
                )
                for key, e in zip(entry_keys, entries, strict=True)
            )
            status = "ok" if supported else "unavailable"
        elif covered_people == subjects and all(
            c["coverage"] in ("covered", "not_linked") for c in coverage
        ):
            status = "nothing_found"
        else:
            status = "unavailable"
        return {
            "status": status,
            "timeline": entries,
            "coverage": coverage,
            "note": "Gaps are unknown. If end_confirmed is false, any end is only an upper "
            "bound. Do not infer play beyond last_confirmed_at or through gaps. "
            "Availability and custom status have no history.",
        }
