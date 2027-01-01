"""The loop that finds rows, against its plain meaning, in some thousand made-up cases.

`_meaning` says it in a few lines: open every candidate in its order and keep what may be told and
is asked for. The loop asks and opens in parts, and for several lists at once, and has to answer the
same. The candidates lie in SQLite, and a small stand-in says what becomes of each."""

from __future__ import annotations

import asyncio
import random
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any

import pytest
import sqlalchemy as sa

from nora.memory.adapters import query_engine_find
from nora.memory.adapters.query_engine_find import SPARE, find
from nora.memory.domain.query_engine import LINKS_UNREAD, REVISIONS_UNREAD, GraphRow

_TABLE = sa.Table(
    "candidate", sa.MetaData(), sa.Column("number", sa.Integer, primary_key=True),
    sa.Column("id", sa.Text), sa.Column("group", sa.Text), sa.Column("at", sa.Integer),
    sa.Column("link", sa.JSON))
_LOST = "its_content_is_withheld"
#: What may become of a row, and how often: most may be told. The last two are of one that has a
#: later version, where what stands now is asked for.
_FATES = {"told": 10, "closed": 4, "deleted": 1, "not asked for": 1, "unreadable": 1, "unsure": 1,
          "replaced": 1, "replaced without end": 1}


class _Read:
    """What the loop asks of a read: which links are known, and how each row stands."""

    def __init__(self, conn: sa.Connection, fates: dict[str, str]) -> None:
        self.conn, self.fates = conn, fates
        self.asked = 0
        self._budget = SimpleNamespace(seconds=40, rows=64)
        self._deadline = asyncio.get_running_loop().time() + 1_000
        self._conn, self._links_missed, self._unsure = self, 0, set[str]()
        self.ends_at = self._deadline

    async def execute(self, statement: Any, asked: dict[str, Any]) -> sa.CursorResult[Any]:
        self.asked = max(self.asked, asked["taken"])
        return self.conn.execute(statement, asked)

    def may_begin(self) -> None: ...

    def know_tables(self, tables: dict[str, str]) -> None: ...

    @contextmanager
    def unsure(self) -> Any:
        self._unsure = set()
        yield self._unsure

    def _known(self, keys: tuple[str, ...]) -> list[str]:
        unsure = {key for key in keys if self.fates[key] == "unsure"}
        self._unsure |= unsure
        self._links_missed += len(unsure)
        return [key for key in keys if self.fates[key] not in ("closed", "unsure")]

    async def _carried(self, links: tuple[str, ...]) -> set[str]:
        return set(self._known(links))

    async def _open(self, keys: tuple[str, ...], _: str) -> list[tuple[GraphRow, None]]:
        return [(_row(key, self.fates[key]), None) for key in self._known(keys)]


    async def _open_by(self, links: tuple[str, ...], keys: tuple[str, ...], how: str) -> Any:
        return await self._carried(links), await self._open(keys, how)

    async def _resolve_from(self, rows: dict[str, GraphRow], _: bool) -> Any:
        now, endless = await _advance(self, rows)
        return tuple(now.values()), endless


async def _advance(_: Any, rows: dict[str, GraphRow]) -> tuple[dict[str, GraphRow], bool]:
    now = {key: _row(f"head of {key}", "told") if row.state == "replaced" else row
           for key, row in rows.items() if row.state != "replaced without end"}
    return now, len(now) < len(rows)


def _row(key: str, fate: str) -> GraphRow:
    return GraphRow("unit", key, "claim", "claim", fate, None, deleted_source=fate == "deleted",
                    unavailable=_LOST if fate == "unreadable" else None)


def _asked_for(row: GraphRow) -> bool:
    return row.state == "told" or row.unavailable is not None


def _meaning(
    candidates: list[tuple[int, Any]], fates: dict[str, str], places: int | None, within: int,
    current: bool,
) -> tuple[dict[str, int], bool, set[str], int]:
    """What is found of one list and where, whether it stopped, what was unread, how far it went."""
    found, told, unread, on_page = dict[str, int](), set[str](), dict[str, str](), dict[str, str]()
    for many, (at, one) in enumerate(candidates, 1):
        all_of_it = {fates[one.id], *(fates[link] for link in one.link)}
        fate = next((worst for worst in ("closed", "unsure") if worst in all_of_it), fates[one.id])
        if fate == "closed":
            continue
        if fate not in ("unsure", "deleted"):
            told.add(one.id)
        if len(told) > within:
            return found, True, set(unread.values()), many
        key = f"head of {one.id}" if current and fate == "replaced" else one.id
        if fate == "unsure":
            unread.setdefault(one.id, LINKS_UNREAD)
        elif current and fate == "replaced without end":
            unread.setdefault(one.id, REVISIONS_UNREAD)
        elif fate == "unreadable":
            unread.setdefault(one.id, _LOST)
        elif key not in found and (fate == "told" or key != one.id):
            found[key] = at
            unread.pop(one.id, None)
            if len(found) == places:
                on_page = dict(unread)
            if places is not None and len(found) > places:
                return found, False, set(on_page.values()), many
    return found, False, set(unread.values()), len(candidates)


def _made_up(dice: random.Random) -> tuple[list[dict[str, Any]], dict[str, str]]:
    groups = [f"group {n}" for n in range(dice.choice((1, 1, 2, 3, 8)))]
    many = dice.choice((0, 3, 12, 40, 150))
    links = [f"link {n}" for n in range(6)]
    weights = [dice.random() * often for often in _FATES.values()]
    fates = {key: dice.choices(list(_FATES), weights)[0] for key in (
        *(f"row {n}" for n in range(many or 1)), *links)}
    # One group may have far more than another, a row may come twice, and many at one time.
    return [{
        "id": f"row {dice.randrange(many)}", "at": dice.randrange(dice.choice((2, many))),
        "group": dice.choice(groups[:dice.randint(1, len(groups))]),
        "link": dice.sample(links, dice.choice((0, 0, 0, 1, 2))),
    } for _ in range(many)], fates


@pytest.mark.parametrize("part", range(4))
async def test_the_loop_answers_as_its_plain_meaning_does(part: int, monkeypatch) -> None:
    dice, c = random.Random(part), _TABLE.c
    engine = sa.create_engine("sqlite://")
    _TABLE.create(engine)
    with engine.connect() as conn:
        for case in range(400):
            # Most of what can go wrong goes wrong where one part ends and the next begins.
            monkeypatch.setattr(query_engine_find, "LARGER", dice.choice((3, 20, 251)))
            monkeypatch.setattr(query_engine_find, "SPARE", dice.choice((0, 2, SPARE)))
            monkeypatch.setattr(query_engine_find, "advance_revisions", _advance, raising=False)
            rows, fates = _made_up(dice)
            conn.execute(sa.delete(_TABLE))
            if rows:
                conn.execute(sa.insert(_TABLE), rows)
            places, grouped = dice.choice((None, 1, 2, 5, 30)), dice.random() < 0.6
            within = dice.choice((1, 2, 7, 60, 1_000))
            current = dice.random() < 0.3
            in_order = conn.execute(sa.select(_TABLE).order_by(
                c.at.desc(), c.id, c.group, c.link)).all()
            lists: dict[str, list[tuple[int, Any]]] = {}
            for at, one in enumerate(in_order):
                lists.setdefault(one.group if grouped else "", []).append((at, one))
            each = [_meaning(those, fates, places, within, current) for those in lists.values()]

            statement = sa.select(c.id, *((c.group,) if grouped else ()), c.link).order_by(
                c.at.desc())
            read = _Read(conn, fates)
            answer = (await find(read, statement, places, keep=_asked_for, within=within,
                                 current=current)).answer()
            told = f"{part}/{case}: {places=} {within=} {grouped=} {current=}"
            assert [row.graph_id for row in answer.values] == [key for _, key in sorted(
                (at, key) for found, *_ in each for key, at in found.items())], told
            assert (answer.stop is not None) is any(more for _, more, *_ in each), told
            unread = set[str]().union(*(causes for *_, causes, _ in each))
            assert set((answer.cause or "").split(", ")) - {""} == unread, told
            assert answer.status == ("partial" if unread else "ok"), told
            # It goes no further than where the last list is full, or twice as far.
            first = (within if places is None else places) + 1 + query_engine_find.SPARE
            assert read.asked <= first + 2 * max((many for *_, many in each), default=0), told
