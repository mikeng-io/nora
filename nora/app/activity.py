"""Run digital sources and serve the room's admitted heads and timeline."""

import asyncio
import logging
from collections.abc import Mapping
from datetime import datetime
from typing import Any

import sqlalchemy as sa

from nora import memory
from nora.access import IdentityAccess
from nora.domain.activity import MAX_GAP_MS, POLL_SECONDS, ActivitySource
from nora.domain.lineage import LiveRoom
from nora.domain.source_coverage import judge
from nora.infra.sql.activity import SqlActivityStore, digest, reference
from nora.infra.sql.activity_schema import HEAD
from nora.infra.sql.source_coverage import coverage_rows, epoch_millis

log = logging.getLogger(__name__)


class DigitalActivity:
    def __init__(
        self,
        store: SqlActivityStore,
        access: IdentityAccess,
        graph: Any,
        sources: tuple[ActivitySource, ...],
    ):
        self._store = store
        self._access = access
        self._graph = graph
        self.sources = sources

    async def run(self) -> None:
        async with asyncio.TaskGroup() as tasks:
            for source in self.sources:
                tasks.create_task(self._run(source))

    async def _run(self, source: ActivitySource) -> None:
        while True:
            try:
                await self.collect(source)
            except Exception:
                log.exception("Digital activity collection failed for %s", source.source)
            await asyncio.sleep(POLL_SECONDS)

    async def collect(self, source: ActivitySource) -> None:
        accounts: set[str] = set()
        for ref in await self._access.person_refs():
            if await self._store.registration.scope.person_units(ref.person_id):
                accounts.update(await self._access.platform_ids(source.source, ref.person_id))
        if accounts:
            async for item in source.observations(frozenset(accounts)):
                if item.source == source.source and item.account_id in accounts:
                    await self._store.record(item)

    async def room_members(self, platform: str, room: str, unit: str) -> set[str]:
        """Intersect live membership with the same room authority the graph uses."""
        if self._store.registration.scope.room_unit(platform, room) != unit:
            return set()
        return {ref.person_id for ref in await self._access.room_refs(platform, room)}

    async def _links(self, unit: str, people: Mapping[str, str]) -> dict[tuple[str, str], set[str]]:
        links = {}
        for person in people:
            if unit not in await self._store.registration.scope.person_units(person):
                continue
            for adapter in self.sources:
                source = adapter.source
                ids = await self._access.platform_ids(source, person)
                links[person, source] = {digest(source, account, person) for account in ids}
        return links

    async def live(
        self,
        unit: str,
        people: Mapping[str, str],
        now: datetime,
    ) -> list[dict[str, Any]]:
        links = await self._links(unit, people)
        if not links:
            return []
        h = HEAD.c
        async with self._store.engine.connect() as conn:
            heads = {
                (r.person_id, r.source): r
                for r in await conn.execute(
                    sa.select(
                        h.person_id,
                        h.source,
                        h.account_key,
                        h.observed_at,
                        h.visibility,
                        h.availability,
                        h.activities,
                    ).where(h.person_id.in_(people), h.units.contains([unit]), h.observed_at <= now)
                )
            }
        result = []
        for (person, source), keys in links.items():
            row = heads.get((person, source))
            item: dict[str, Any] = {
                "person": people[person],
                "source": source,
                "visibility": "unavailable" if keys else "not_linked",
            }
            if row and row.account_key in keys:
                item["observed_at"] = row.observed_at.isoformat()
                if epoch_millis(now) - epoch_millis(row.observed_at) <= MAX_GAP_MS:
                    item["visibility"] = row.visibility
                    if row.visibility == "observed":
                        item["availability"] = row.availability
                        item["activities"] = [
                            {"kind": a["kind"], "title": a["title"]} for a in row.activities
                        ]
            result.append(item)
        return result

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
        historical: bool = False,
    ) -> dict[str, Any]:
        links = await self._links(unit, people)
        subjects = frozenset(person for person, _ in links)
        coverage = []
        entries = []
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
                coverage.append({"person": people[person], "source": source, "coverage": state})
        reading = memory.ReadingRoom(platform, room, LiveRoom(subjects), expected_unit=unit)
        async with self._graph.open_audience(
            reading,
            frozenset(),
            memory.GraphReadTime(now, system_at=now if historical else None),
            memory.GraphReadBudget(128, 128, 1, 128, 128, 10),
        ) as read:
            async for row in read.activity_rows(subjects, start, end):
                data = row.image
                if not data or data["person_id"] not in subjects:
                    continue
                entries.append(
                    {
                        "person": people[data["person_id"]],
                        "source": data["source"],
                        "kind": data["activity"],
                        "title": data["title"],
                        "event": data.get("event", "session"),
                        "start": data["valid_from"],
                        "end": data.get("valid_to"),
                    }
                )
        status = (
            "ok"
            if entries
            else (
                "nothing_found"
                if all(c["coverage"] in ("covered", "not_linked") for c in coverage)
                else "unavailable"
            )
        )
        return {
            "status": status,
            "timeline": entries,
            "coverage": coverage,
            "note": "Gaps are unknown. An open session has no confirmed end. "
            "Availability and custom status have no history.",
        }
