"""The registry's rows follow `policy.toml` for the audit log to point at: the file wins, what
leaves it is marked and kept, nothing answers from the rows, and Nora starts without them."""

from __future__ import annotations

import re
from dataclasses import asdict, replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
import sqlalchemy as sa

from nora.app.registry_cli import run_compare, run_import
from nora.config_reload import ReloadFiles
from nora.domain.access_contract import Action
from nora.domain.managed import OperationJournalState, OperationRecord
from nora.domain.registry_rows import FOLLOWED, IMPORTED, RegistryRefusedError
from nora.domain.resource_registry import DiscoveredRooms
from nora.infra.sql.audit_log_reads import Viewer
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.item_registration import serve_every_unit
from nora.infra.sql.registry_rows import SqlRegistryRecord
from nora.infra.sql.schema_managed import (
    ACCESS_STATEMENT,
    MANAGED_PERSON,
    RESOURCE_CHANNEL_LISTING,
    RESOURCE_CHANNEL_OBSERVATION,
)
from nora.obs.metrics import Metrics
from nora.people import RegistryFollower, import_registry
from nora.people.adapters.file_backend import FileTopologySource
from nora.people.app.registry_change import change_registry
from nora.people.app.registry_from_file import rows_from_policy
from nora.platform.discord.channels import StaticChannelDirectory
from tests.infra.test_audit_log import OUR, Logged, a_pass
from tests.process_logins import own_logins
from tests.unit.registry_shape import (
    CLUB,
    LAB,
    OBSERVED,
    PEOPLE,
    POLICY,
    VOICE,
    directory,
    discovery,
    file_policy,
    write_pair,
)

ROOT = Path(__file__).resolve().parents[2]
ALL = Viewer(frozenset({"friends", "club", "lab-9"}), instance=True)
BOARD = "telegram/-1001000000002"
IDS = sa.text("""
    SELECT a.native_id, r.id, res.state, o.kind, u.slug AS unit, r.label
      FROM room r JOIN resource res USING (id) JOIN resource u ON u.id = r.unit_id
      JOIN managed_operation o ON o.id = res.operation_id
      LEFT JOIN platform_address a ON a.room_id = r.id AND a.is_main""")


class Installed:
    """A Nora whose rooms stand in a file, over a database."""

    def __init__(self, engine, folder: Path) -> None:
        self.engine, self.folder = engine, folder
        self.record = SqlRegistryRecord(engine)
        self.channels, self.now = directory(), 0.0
        write_pair(folder)
        self.reload = ReloadFiles(
            policy_path=folder / "policy.toml", identity_path=folder / "identity.toml",
            ai_peer="nora", metrics=Metrics(), policy_channels=self.channels,
            discovered_rooms=discovery())
        self.reload.after = RegistryFollower(
            self.record, lambda: self.reload.policy.current, self.reload.discovered_rooms,
            clock=lambda: self.now)

    async def say(self, text: str) -> None:
        (self.folder / "policy.toml").write_text(text)
        await self.reload.apoll()

    async def rooms(self) -> dict:
        async with self.engine.connect() as conn:
            return {row.native_id: row for row in await conn.execute(IDS)}

    async def marks(self) -> dict:
        async with self.engine.connect() as conn:
            return {row.native_id: tuple(row)[1:] for row in await conn.execute(sa.text(
                "SELECT a.native_id, res.state, r.is_home, r.is_voice, r.label FROM room r "
                "JOIN resource res USING (id) JOIN platform_address a "
                "ON a.room_id = r.id AND a.is_main"))}

    async def count(self, table: str) -> int:
        async with self.engine.connect() as conn:
            return await conn.scalar(sa.select(sa.func.count()).select_from(sa.table(table)))


@pytest.fixture
async def nora(clean_pg_url, tmp_path):
    engine = serve_every_unit(create_sql_engine(clean_pg_url))
    async with engine.begin() as conn:
        await conn.execute(
            sa.insert(RESOURCE_CHANNEL_OBSERVATION), [asdict(row) for row in OBSERVED])
        await conn.execute(sa.insert(RESOURCE_CHANNEL_LISTING), [
            {"guild_id": guild, "listed_at": datetime.now(UTC)} for guild in (CLUB, LAB)])
    yield Installed(engine, tmp_path)
    await engine.dispose()


def without(native: str, text: str = POLICY) -> str:
    """The file without the entry that names `native`."""
    head, *entries = text.split("[[conversations]]")
    return "[[conversations]]".join([head, *(one for one in entries if f'"{native}"' not in one)])


async def test_the_rows_say_what_the_file_says_and_that_it_said_it(nora):
    await nora.reload.follow()
    assert await nora.record.read() == rows_from_policy(nora.reload.policy.current, OBSERVED)
    assert {row.kind for row in (await nora.rooms()).values()} == {FOLLOWED}
    written = await nora.count("row_history")
    for _ in range(3):
        await nora.reload.apoll()
    await RegistryFollower(  # the next start
        nora.record, lambda: nora.reload.policy.current, nora.reload.discovered_rooms)()
    assert await nora.count("row_history") == written and await nora.count("managed_operation") == 1


async def test_an_entry_names_its_unit_and_room_once_they_followed(nora):
    logged = Logged(nora.engine)
    with a_pass("friends", id_="before", room="telegram:-1001000000001"):
        pass
    await logged.background.drain()
    await nora.reload.follow()
    with a_pass("friends", id_="after", room="telegram:-1001000000001"):
        pass
    before, after = (await logged.seen(ALL))[::-1]
    assert (before.unit, before.room_id) == (None, None)
    assert (after.unit, after.room_id) == ("friends", (await nora.rooms())["-1001000000001"].id)
    assert await logged.seen(OUR) == []


async def test_what_leaves_the_file_is_marked_and_kept_and_comes_back_as_the_same(nora):
    logged = Logged(nora.engine)
    await nora.reload.follow()
    board = (await nora.rooms())["-1001000000002"]
    with a_pass("club", room="telegram:-1001000000002"):
        pass
    await logged.background.drain()

    await nora.say(without("-1001000000002"))
    gone = (await nora.rooms())["-1001000000002"]
    assert (gone.id, gone.state, gone.label) == (board.id, "removed", "Board")
    assert [entry.room_id for entry in await logged.seen(ALL)] == [board.id]
    assert BOARD not in {room.key for room in (await nora.record.read()).without_removed().rooms}

    await nora.say(POLICY)
    back = (await nora.rooms())["-1001000000002"]
    assert (back.id, back.state) == (board.id, "active")


async def test_a_unit_and_a_server_that_leave_take_their_rooms_along(nora):
    await nora.reload.follow()
    before = await nora.rooms()
    text = POLICY
    for native in (LAB, f"{LAB}/100000000000000904", "120360000000000002@g.us",
                   "17800000000000001"):
        text = without(native, text)
    # Which units there are is taken up at a start alone.
    write_pair(nora.folder, text.replace('[units.lab-9]\nname = "Lab"\n', ""))
    policy = file_policy(nora.folder, (nora.folder / "policy.toml").read_text())
    await RegistryFollower(nora.record, lambda: policy, discovery())()
    after = await nora.rooms()
    assert {row.id for row in before.values()} == {row.id for row in after.values()}
    assert {row.state for row in after.values() if row.unit == "lab-9"} == {"removed"}
    rows = await nora.record.read()
    assert {unit.key: unit.state for unit in rows.units}["lab-9"] == "removed"
    assert {space.native_id: space.state for space in rows.spaces} == {
        CLUB: "active", LAB: "removed"}
    assert rows.without_removed() == rows_from_policy(policy, OBSERVED)


async def test_a_group_that_its_platform_gave_another_id_stays_the_same_room(nora):
    await nora.reload.follow()
    board = (await nora.rooms())["-1001000000002"]
    await nora.say(POLICY.replace(
        'id = "-1001000000002"', 'id = "-1009000000009"\nalso_ids = ["-1001000000002"]'))
    rooms = await nora.rooms()
    assert rooms["-1009000000009"].id == board.id and "-1001000000002" not in rooms
    assert (await nora.record.read()) == rows_from_policy(nora.reload.policy.current, OBSERVED)


async def test_a_room_whose_id_means_something_else_now_is_kept_for_what_happened_in_it(nora):
    await nora.reload.follow()
    travel, board = (row.id for row in map((await nora.rooms()).get, (
        "-1001000000001", "-1001000000002")))
    # The one is an id of the other now, and a channel that was a room is ignored.
    topic = f"{CLUB}/100000000000001003"
    channel = (await nora.rooms())[topic].id
    await nora.say(without("-1001000000002").replace(
        '"-4000001"', '"-4000001", "-1001000000002"').replace(
        'ignore = ["Bots", "log"]', 'ignore = ["Bots", "log", "Topic 3"]'))
    async with nora.engine.connect() as conn:
        kept = {row.id: row for row in await conn.execute(IDS)}
    assert kept[travel].state == "active"
    assert (kept[board].state, kept[board].native_id) == ("removed", None)
    assert (kept[channel].state, kept[channel].native_id) == ("removed", None)
    rows = await nora.record.read()
    assert rows == rows_from_policy(nora.reload.policy.current, OBSERVED)


async def test_rooms_of_a_server_that_cannot_be_listed_are_not_called_removed(nora, tmp_path):
    await nora.reload.follow()
    before = {native: row.state for native, row in (await nora.rooms()).items()}
    # A start with Discord away, and nothing remembered of its channels.
    away = ReloadFiles(
        policy_path=tmp_path / "policy.toml", identity_path=tmp_path / "identity.toml",
        ai_peer="nora", metrics=Metrics(), discovered_rooms=DiscoveredRooms(),
        policy_channels=StaticChannelDirectory({}))
    await RegistryFollower(nora.record, lambda: away.policy.current, away.discovered_rooms)()
    assert {native: row.state for native, row in (await nora.rooms()).items()} == before


async def test_a_home_and_voice_room_that_leaves_an_unlisted_server_makes_room_for_the_next(
    nora, tmp_path, caplog,
):
    text = POLICY.replace('home_room = true\n[[conversations]]\nplatform = "whatsapp"',
                          '[[conversations]]\nplatform = "whatsapp"')
    assert text != POLICY
    await nora.say(text.replace("voice = true", "voice = true\nhome_room = true"))
    desk, ever = f"{CLUB}/{VOICE}", f"{CLUB}/100000000000009999"
    assert (await nora.marks())[desk] == ("active", True, True, "Voice desk")
    # The file names another one while Discord is away, and nothing is known of its channels.
    (tmp_path / "policy.toml").write_text(text.replace(
        desk, ever).replace("voice = true", "voice = true\nhome_room = true"))
    away = ReloadFiles(
        policy_path=tmp_path / "policy.toml", identity_path=tmp_path / "identity.toml",
        ai_peer="nora", metrics=Metrics(), discovered_rooms=DiscoveredRooms(),
        policy_channels=StaticChannelDirectory({}))
    await RegistryFollower(nora.record, lambda: away.policy.current, away.discovered_rooms)()
    marks = await nora.marks()
    assert marks[ever] == ("active", True, True, "Voice desk")
    assert marks[desk] == ("active", False, False, None)  # its removal waits for the listing
    assert not caplog.records


async def test_a_long_description_is_kept_whole_with_every_name(nora, caplog):
    await nora.say(POLICY.replace("Who cooks tonight", "x" * 500))
    rows = await nora.record.read()
    assert rows == rows_from_policy(nora.reload.policy.current, OBSERVED)
    assert "x" * 500 in {room.note for room in rows.rooms}
    assert not caplog.records


@pytest.mark.parametrize("change", [
    ('label = "Club server"', 'label = " "'), ('tools = ["weather"]', 'tools = [" "]'),
    ("Who cooks tonight", "x" * 501)])
async def test_what_a_table_does_not_take_costs_a_name_and_nobody_their_group(nora, caplog, change):
    await nora.say(POLICY.replace(*change))
    rooms = await nora.rooms()
    assert len(rooms) == 40 and {row.unit for row in rooms.values()} == {"friends", "club", "lab-9"}
    assert "without names and settings" in caplog.text and change[1] not in caplog.text
    await nora.say(POLICY)
    assert await nora.record.read() == rows_from_policy(nora.reload.policy.current, OBSERVED)


async def test_a_start_goes_on_without_the_rows_and_they_come_later(nora, caplog):
    async with nora.engine.begin() as conn:
        await conn.execute(sa.text("ALTER TABLE resource RENAME TO resource_away"))
    await nora.reload.follow()  # what a start awaits
    await nora.say(POLICY.replace('"Board"', '"Table"'))
    assert nora.reload.policy.conversation("telegram", "-1001000000002").label == "Table"
    assert "do not follow policy.toml" in caplog.text and "Table" not in caplog.text
    async with nora.engine.begin() as conn:
        await conn.execute(sa.text("ALTER TABLE resource_away RENAME TO resource"))
    await nora.reload.apoll()
    assert await nora.rooms() == {}  # not at each look, or each reload would wait for it
    nora.now += 31
    await nora.reload.apoll()
    assert (await nora.rooms())["-1001000000002"].label == "Table"


async def test_a_file_that_says_nothing_yet_leaves_nothing(nora, tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    policy = file_policy(empty, "")
    await RegistryFollower(nora.record, lambda: policy, None)()
    assert await nora.count("resource") == await nora.count("managed_operation") == 0


async def test_no_row_and_no_operation_names_a_person_or_a_private_room(nora):
    await nora.reload.follow()
    held = [held for held, _ in nora.reload.policy.registry.described()
            if held.address.kind.value == "direct_room"]
    assert held, "the file lists people for a private chat"
    async with nora.engine.connect() as conn:
        for table in ("resource", "unit", "space", "room", "platform_address", "tool_permit",
                      "managed_operation"):
            told = str((await conn.execute(sa.select(sa.text("*")).select_from(
                sa.table(table)))).all())
            assert not re.search(rf"'({'|'.join(PEOPLE)})'|portal|direct_room", told), table


async def test_with_the_rows_there_the_file_still_answers_everything(nora):
    await nora.reload.follow()
    topology = FileTopologySource(nora.reload.policy)
    assert not topology.rooms_on_record and topology.record is None
    assert Action.MANAGE_ROOMS not in topology.management_actions
    assert await topology.refresh(anew=True) is None
    async with nora.engine.begin() as conn:  # rows that say something else are not listened to
        await conn.execute(sa.text("UPDATE room SET location = NOT coalesce(location, false)"))
    assert nora.reload.policy.current == file_policy(nora.folder)


def test_no_module_takes_the_rows_for_an_answer():
    """Whoever reads the tables of the registry is named here, with what for."""
    names = r"(public\.)?\"?(resource|room|space|unit)\b"  # words of a sentence as well
    reads = re.compile(
        r"\bSqlRegistryRecord\(|\bRecordedTree\(|\bschema_registry\b|"
        r"platform_address|tool_permit\b|resource_tree|"
        rf"\bselect\b(?:(?!\.\s).){{0,600}}?\bfrom\s+{names}|\bjoin\s+{names}",
        re.IGNORECASE | re.DOTALL)
    found = {path.relative_to(ROOT / "nora").as_posix() for path in (ROOT / "nora").rglob("*.py")
             if "migrations" not in path.parts and reads.search(path.read_text("utf-8"))}
    assert found == {
        "infra/sql/registry_rows.py", "infra/sql/schema.py",
        "infra/sql/audit_log.py", "infra/sql/audit_log_reads.py",  # what an entry points at
        "infra/sql/managed_publication.py",  # for whom one waits, when two people become one
        "app/registry_cli.py", "app/composition_runtime.py",  # the import, and what follows
        "infra/sql/schema_registry.py", "domain/registry_rows.py",  # what the tables and rows are
        # These only list tables by name: for their history, a copy, and an eval's clock.
        "infra/sql/history.py", "memory/domain/registration.py",
        "subject/trial_time_gate.py",
    }


async def test_once_the_record_says_what_the_policy_is_no_file_writes_into_it(nora):
    async def refreshed() -> None: ...

    nora.reload.policy.follow(refreshed)
    await nora.reload.follow()
    await nora.reload.apoll()
    assert await nora.count("resource") == 0


async def test_rows_that_somebody_changed_are_not_written_over(nora, caplog):
    await nora.reload.follow()
    await change_registry(nora.record, OperationRecord(
        operation_id="by-hand", kind="update_resource", state=OperationJournalState.COMPLETE,
        steps={}), lambda rows: replace(rows, units=frozenset(
            replace(unit, name="Klub") if unit.key == "club" else unit for unit in rows.units)))
    before = await nora.record.read()
    await nora.say(without("-1001000000002"))
    assert await nora.record.read() == before and "update_resource" in caplog.text


async def test_the_main_process_may_write_them_by_its_own_login(clean_pg_url, tmp_path, caplog):
    with own_logins(clean_pg_url) as logins:
        engine = create_sql_engine(logins["main"])
        try:
            nora = Installed(engine, tmp_path)
            await nora.reload.follow()
            await nora.say(without("-1001000000002"))
            assert (await nora.rooms())[BOARD.removeprefix("telegram/")].state == "removed"
            # Its id is another room's now, so it is let go, for which a row is deleted.
            await nora.say(without("-1001000000002").replace(
                '"-4000001"', '"-4000001", "-1001000000002"'))
            assert (await nora.rooms())[None].state == "removed"
            assert not caplog.records
        finally:
            await engine.dispose()


async def test_the_import_takes_the_rows_over_with_their_ids(nora, clean_pg_url, capsys):
    await nora.reload.follow()
    await nora.say(without("-1001000000002"))
    before = {row.id for row in (await nora.rooms()).values()}
    cfg = SimpleNamespace(policy_file=nora.folder / "policy.toml")

    assert await run_compare(cfg, clean_pg_url) == 0
    assert await run_import(cfg, clean_pg_url, apply=False) == 0
    assert "it can be imported" in capsys.readouterr().out
    assert {row.kind for row in (await nora.rooms()).values()} == {FOLLOWED}
    assert await run_import(cfg, clean_pg_url, apply=True) == 0
    assert {row.id for row in (await nora.rooms()).values()} == before
    async with nora.engine.connect() as conn:
        assert await conn.scalar(sa.text(
            "SELECT o.kind FROM resource r JOIN managed_operation o ON o.id = r.operation_id "
            "WHERE r.kind = 'instance'")) == IMPORTED
    assert await run_compare(cfg, clean_pg_url) == 0
    capsys.readouterr()
    assert await run_import(cfg, clean_pg_url, apply=True) == 0
    assert "handed over already" in capsys.readouterr().out

    # Until Nora answers from the rows the file goes on winning, also after an import.
    await nora.say(POLICY)
    assert (await nora.rooms())["-1001000000002"].state == "active"


async def test_the_import_still_refuses_what_it_refused_with_empty_tables(nora):
    await nora.reload.follow()
    async with nora.engine.begin() as conn:
        await conn.execute(sa.insert(MANAGED_PERSON).values(person_id="ada"))
        await conn.execute(sa.insert(ACCESS_STATEMENT).values(
            subject_id="ada", action="view", resource_kind="group_room", resource_key="signal/gone",
            effect="allow", source="authored", operation_id="o"))
    before = await nora.record.read()
    with pytest.raises(RegistryRefusedError, match="signal/gone, which is not registered"):
        await import_registry(
            nora.record, nora.reload.policy.current, OBSERVED, directory(), apply=True)
    assert await nora.record.read() == before
