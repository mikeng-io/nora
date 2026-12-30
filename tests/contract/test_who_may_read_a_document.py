"""Who may read a document, by the people of docs/design/principles.md: one verdict on every way to
it, over both implementations of `DocumentStore`. Placeholders."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any
from uuid import UUID, uuid4

import pytest

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.app.documents_service import DocumentService
from nora.documents import encode_blob_key
from nora.documents.app.reads import DocumentReads
from nora.documents.wire import ClearedReaders
from nora.domain.api import ReadOutcome
from nora.domain.documents import DocumentReader, RevisionIn, handle_of
from nora.domain.lineage import PORTAL, ROW, Lineage, LiveRoom, message, unresolved
from nora.domain.models import PersonRef
from nora.infra.sql.documents import SqlDocumentStore
from nora.memory import gathering, note_sources
from nora.persons import Persons
from nora.policy import Conversation, Policy
from nora.testing import FakeBlobStore, FakeMediaObjectStore
from nora.testing.managed import FakeBindingStore
from tests.contract.test_document_store_contract import store as store
from tests.fakes import answering

ANNA, BEN, CARL, DORA = "anna", "ben", "carl", "dora"
EVERYBODY = (ANNA, BEN, CARL, DORA)
FRIENDS, GAMES, OPEN = "friends", "games", "open"
F, G, OPEN_ROOM = (f"signal:{room}" for room in (FRIENDS, GAMES, OPEN))
A = f"{PORTAL}:{ANNA}"
PEOPLE: Mapping[str, set[str]] = {FRIENDS: {ANNA, BEN, CARL}, GAMES: {ANNA, BEN}}
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
OPEN_TO_ALL = "*"


class World:
    """The rooms and their people as they are now, and the documents that were made there."""

    def __init__(self, store: Any) -> None:
        self.store, self.blobs = store, FakeBlobStore()
        self.people: dict[str, set[str] | str] = {k: set(v) for k, v in PEOPLE.items()}
        self.pictures: dict[UUID, str] = {}
        self.suspended: set[str] = set()
        self.unasked = False  # Nobody could look who is in a room.

    @property
    def readers(self) -> ClearedReaders:
        rooms = tuple(
            Conversation("signal", frozenset({key}), None if isinstance(who, str)
                         else frozenset(who), primary_id=key, unit="unit")
            for key, who in self.people.items())
        policy = Policy(rooms, _by_id={("signal", r.primary_id): r for r in rooms},
                        _primary="unit", dm_persons=frozenset(EVERYBODY))
        access = IdentityAccess.for_files(Persons(
            {who: PersonRef(who, who.title()) for who in EVERYBODY}, {},
            _suspended=frozenset(self.suspended)), policy)

        async def who_is_there(platform: str, room: str) -> LiveRoom | None:
            who = self.people.get(room, {room})
            return None if self.unasked else LiveRoom(
                frozenset(EVERYBODY if isinstance(who, str) else who))

        return ClearedReaders(
            access, LineagePolicy.from_policy(policy, access=access), who_is_there=who_is_there)

    @property
    def service(self) -> DocumentService:
        return DocumentService(
            store=self.store, records=object(), media=FakeMediaObjectStore(()), media_window=5,
            readers=self.readers, room_ids=lambda _platform, room: frozenset({room}),
            is_person=answering(lambda who: who in EVERYBODY))

    async def made(
        self, *revisions: Any, room: str = GAMES, by: str = ANNA, platform: str = "signal",
    ) -> UUID:
        """A document whose revisions rest on these sources, each with a picture."""
        key = uuid4()
        picture = await self.blobs.put(data=PNG + key.bytes)
        self.pictures[key] = picture
        revision = [RevisionIn(
            title=f"Plan {n}", spec=_spec(f"Plan {n}"), text=f"Plan {n} canoe",
            sha256="a" * 64, media=(picture,), written_by="tag:1", sources=sources,
        ) for n, sources in enumerate(revisions, start=1)]
        await self.store.create(document_id=key, platform=platform, conversation_id=room,
                                created_by=by, revision=revision[0])
        for n, later in enumerate(revision[1:], start=1):
            out = await self.store.add_revision(document_id=key, base_revision=n, revision=later)
            assert out.status == "ok"
        return key

    async def verdicts(self, person: str, key: UUID) -> dict[str, str]:
        """What each way to one document answers a person on their own pages."""
        reads = DocumentReads(store=self.store, bindings=FakeBindingStore(), readers=self.readers,
                              blobs=self.blobs, primary_room=lambda _platform, room: room)
        ref = str(key)
        listed = await reads.list_documents(person)
        searched = await reads.list_documents(person, query="canoe")
        return {
            **{way: ("ok" if page.payload is not None and key in {
                shown.stored.id for shown in page.payload.items} else "nothing_found")
                if page.outcome is ReadOutcome.OK else page.outcome.value
                for way, page in (("list", listed), ("query", searched))},
            "open": (await reads.get_document(person, ref=ref)).outcome.value,
            "revisions": (await reads.list_revisions(person, ref=ref)).outcome.value,
            "one revision": (await reads.get_revision(
                person, ref=ref, revision_ref="1")).outcome.value,
            **({"picture": (await reads.get_blob(
                person, encode_blob_key(key, self.pictures[key]))).outcome.value}
               if key in self.pictures else {}),
            "link in chat": (await reads.get_document(person, ref=handle_of(key))).outcome.value,
        }

    async def read_by(self, key: UUID, people: Iterable[str] = EVERYBODY) -> set[str]:
        """Who reads it, where every way to it has to say the same."""
        found = set()
        for person in people:
            verdicts = await self.verdicts(person, key)
            assert len(set(verdicts.values())) == 1, (person, verdicts)
            verdict = verdicts["open"]
            assert verdict in ("ok", "nothing_found"), (person, verdict)
            if verdict == "ok":
                found.add(person)
        return found

    async def in_room(self, key: UUID, asker: str, room: str = GAMES) -> str:
        """What Nora reads in the room when `asker` asks."""
        found = await self.service.read(
            platform="signal", conversation_id=room, document_id=key, person_id=asker)
        return found.status

    async def publish(self, by: str = ANNA, room: str = GAMES, **revises: Any) -> Any:
        return await self.service.publish(
            platform="signal", conversation_id=room, person_id=by, raw=_spec("Plan"),
            written_by="tag:1", **revises)


def _spec(title: str) -> dict[str, Any]:
    return {"version": 1, "root": {"type": "Page", "props": {"title": title}, "children": [
        {"type": "Markdown", "props": {"text": "Bring the canoe."}}]}}


def _from(*rooms: str) -> list[Any]:
    return Lineage.of({ROW: [message(room) for room in rooms]}).to_json()


@pytest.fixture
def world(store: Any) -> World:
    return World(store)


@pytest.mark.parametrize(("sources", "room", "by", "readers"), [
    (_from(G), GAMES, ANNA, {ANNA, BEN}),
    (_from(F), FRIENDS, BEN, {ANNA, BEN, CARL}),
    (_from(G, F), GAMES, ANNA, {ANNA, BEN}),
    (_from(F, G), FRIENDS, CARL, {ANNA, BEN}),
    (None, GAMES, ANNA, {ANNA, BEN}),
    ([*_from(G), unresolved(G).to_json()], GAMES, ANNA, {ANNA, BEN}),
    (_from(G, A), GAMES, ANNA, {ANNA}),
    ([["perception", None, G, [["message", None, F]]]], GAMES, ANNA, {ANNA, BEN}),
    (_from(G, "signal:elsewhere"), GAMES, ANNA, set()),
    (_from(OPEN_ROOM), OPEN, CARL, {CARL}),
    (_from(OPEN_ROOM, F), OPEN, CARL, {CARL}),
    (_from(OPEN_ROOM, G), OPEN, CARL, set()),
], ids=["a room", "the wider room", "two rooms, made in the narrow one",
        "two rooms, made in the wide one", "not known", "a source that could not be placed",
        "a private chat too", "what a source had read", "a room that is gone",
        "a room that names nobody", "that room and one its asker is in",
        "that room and one its asker is not in"])
async def test_every_way_to_a_document_gives_the_same_verdict(
    world: World, sources: Any, room: str, by: str, readers: set[str],
) -> None:
    world.people[OPEN] = OPEN_TO_ALL
    key = await world.made(sources, room=room, by=by)
    assert await world.read_by(key) == readers


async def test_who_joins_reads_what_all_its_rooms_let_them_and_who_leaves_reads_nothing(
    world: World,
) -> None:
    key = await world.made(_from(G, F))
    assert await world.read_by(key) == {ANNA, BEN}

    world.people[GAMES] = {ANNA, BEN, CARL, DORA}
    assert await world.read_by(key) == {ANNA, BEN, CARL}, "Dora was never in Friends"

    world.people[GAMES] = {BEN, CARL}
    assert await world.read_by(key) == {BEN, CARL}, "who asked for it has no access of their own"

    world.people[FRIENDS] = {ANNA, CARL}
    assert await world.read_by(key) == {CARL}


async def test_a_suspended_person_reads_nothing(world: World) -> None:
    key = await world.made(_from(G))
    world.suspended = {ANNA}
    assert await world.read_by(key) == {BEN}


async def test_a_revision_somebody_may_not_read_closes_the_whole_document_to_them(
    world: World,
) -> None:
    key = await world.made(_from(F), _from(F, G), _from(F), room=FRIENDS)
    assert await world.read_by(key) == {ANNA, BEN}
    assert await world.read_by(await world.made(_from(F), _from(F), room=FRIENDS)) == {
        ANNA, BEN, CARL}


async def test_what_is_closed_takes_no_place_from_what_is_open(world: World) -> None:
    opened = await world.made(_from(F), room=FRIENDS)
    for _ in range(3):
        await world.made(_from(F, G), room=FRIENDS)
        # Of a room that is open to Carl, and yet not his to know: where somebody was.
        await world.made([*_from(F), ["presence", DORA, F]], room=FRIENDS)
    reader = await world.readers.oneself(CARL)
    page = await world.store.page_visible(reader=reader, limit=1)
    assert [item.id for item in page.items] == [opened] and not page.has_more
    listed = await world.store.list_room(
        platform="signal", conversation_ids=frozenset({FRIENDS}), limit=1, reader=reader)
    assert [item.id for item in listed] == [opened]


async def test_who_asked_in_a_room_that_names_nobody_reads_it_while_they_may_use_it(
    world: World,
) -> None:
    world.people[OPEN] = OPEN_TO_ALL
    key = await world.made(_from(OPEN_ROOM), room=OPEN, by=CARL)
    assert await world.in_room(key, CARL, OPEN) == "ok"
    assert await world.in_room(key, ANNA, OPEN) == "refused"
    world.people[OPEN] = {ANNA}
    assert await world.read_by(key) == {ANNA}, "the room names somebody now, and not Carl"
    assert await world.in_room(key, CARL, OPEN) == "refused"


async def test_nobody_reads_on_in_a_room_that_is_closed_to_everybody(world: World) -> None:
    world.people[OPEN] = OPEN_TO_ALL
    key = await world.made(_from(OPEN_ROOM), room=OPEN, by=CARL)
    assert await world.read_by(key) == {CARL}
    world.people[OPEN] = set()
    assert await world.read_by(key) == set()
    assert await world.in_room(key, CARL, OPEN) != "ok"


async def test_the_database_looks_only_where_the_reader_may(
    world: World, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each document found is asked about again; here that is taken away."""
    if not isinstance(world.store, SqlDocumentStore):
        return  # The store in memory has no search to narrow.
    opened = await world.made(_from(F), room=FRIENDS)
    for revisions, room in (((_from(F, G),), FRIENDS), ((_from(F, G), _from(F)), FRIENDS),
                            ((_from(G),), GAMES)):
        await world.made(*revisions, room=room)
    reader = await world.readers.oneself(CARL)
    monkeypatch.setattr(DocumentReader, "permits", lambda *_: True)
    page = await world.store.page_visible(reader=reader, limit=9)
    assert [item.id for item in page.items] == [opened]


async def test_nora_reads_a_document_in_its_room_only_where_everybody_there_may_know_it(
    world: World,
) -> None:
    key = await world.made(_from(G, F))
    assert await world.in_room(key, ANNA) == "ok"
    assert await world.in_room(key, CARL) == "refused"
    world.people[GAMES] = {ANNA, BEN, DORA}
    assert await world.in_room(key, ANNA) == "refused", "Dora hears it too"
    assert await world.read_by(key) == {ANNA, BEN}
    own = await world.made(_from(G))
    assert await world.in_room(own, DORA) == "ok"


async def test_what_nobody_could_look_up_is_unavailable_and_a_room_still_shows_its_own(
    world: World,
) -> None:
    both, own = await world.made(_from(G, F)), await world.made(_from(G))
    world.unasked = True
    assert await world.in_room(both, ANNA) == "unavailable"
    assert await world.in_room(own, ANNA) == "ok"


async def test_a_list_of_people_that_was_not_read_is_never_nothing(
    world: World, monkeypatch: pytest.MonkeyPatch,
) -> None:
    await world.made(_from(G))

    async def unread(self: ClearedReaders, person: str) -> DocumentReader:
        return DocumentReader(asked=frozenset({("signal", GAMES)}), unread=True)

    key = await world.made(_from(G))
    monkeypatch.setattr(ClearedReaders, "oneself", unread)
    assert set((await world.verdicts(ANNA, key)).values()) == {"unavailable"}


async def test_a_document_keeps_the_rooms_its_pass_looked_into(world: World) -> None:
    with gathering(G):
        note_sources(Lineage.from_json(_from(F)))
        made = await world.publish()
    assert made.status == "ok"
    stored = await world.store.get(document_id=made.document_id)
    assert stored.summary.sources == (_from(G, F),)
    assert await world.read_by(made.document_id) == {ANNA, BEN}

    with gathering(G):  # A later pass looked into nothing else, and changes the same document.
        assert (await world.publish(document_id=made.document_id, base_revision=1)).status == "ok"
    later = await world.store.get(document_id=made.document_id)
    assert later.summary.sources == (_from(G, F), _from(G, F)), "a change keeps what it changed"


async def test_a_document_that_a_reader_may_not_know_is_not_saved(world: World) -> None:
    world.people[GAMES] = {ANNA, BEN, DORA}
    with gathering(G):
        note_sources(Lineage.from_json(_from(F)))
        refused = await world.publish()
    assert refused.status == "refused"
    assert [finding.rule for finding in refused.findings] == ["closed_to_a_reader"]
    with gathering(G):
        own = await world.publish()
    assert own.status == "ok"
    with gathering(G):
        note_sources(Lineage.from_json(_from(F)))
        changed = await world.publish(document_id=own.document_id, base_revision=1)
    assert changed.status == "refused"
    assert (await world.store.get(document_id=own.document_id)).summary.revision == 1


async def test_who_may_not_read_a_document_does_not_hold_up_its_next_revision(
    world: World,
) -> None:
    key = await world.made(_from(G, F))
    world.people[GAMES] = {ANNA, BEN, DORA}
    reader = world.readers
    summary = (await world.store.get(document_id=key)).summary
    assert await reader.cleared("signal", GAMES, ANNA, summary, _from(G, F))
    assert not await reader.cleared("signal", GAMES, ANNA, None, _from(G, F))


async def test_a_document_whose_sources_were_not_gathered_is_saved_and_stays_in_its_room(
    world: World,
) -> None:
    made = await world.publish()  # No pass gathers anything here.
    assert made.status == "ok"
    with gathering(G):
        note_sources(None)
        unsaid = await world.publish()
    assert unsaid.status == "ok"
    for key in (made.document_id, unsaid.document_id):
        assert await world.in_room(key, BEN) == "ok"
        assert await world.read_by(key) == {ANNA, BEN}
        assert unresolved(G).to_json() in (
            await world.store.get(document_id=key)).summary.sources[0]


async def test_a_private_chats_document_is_read_by_its_holder_alone(world: World) -> None:
    key = await world.made(_from(A, F), room=ANNA, platform=PORTAL)
    assert await world.read_by(key) == {ANNA}
