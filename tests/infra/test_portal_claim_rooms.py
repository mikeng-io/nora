"""A person is shown only claims from rooms known to be shared, or from their own DM."""
from datetime import timedelta

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.domain.lineage import ROW, Lineage, unresolved
from nora.infra.sql.cognitive_graph_schema import DISPUTE, REGISTRY
from nora.memory.domain.retrieval import RetrievalUnavailableError
from tests.infra.managed_member_access import claims_page, managed_member_access
from tests.infra.test_retrieval_scope import AT, DM, OTHER, PERSON, ROOM, UNIT, write_edge
from tests.infra.test_retrieval_scope import scenario as scenario


async def test_portal_shows_own_private_chat_and_group_claims_but_nobody_elses(scenario):
    mine, theirs, group = f"portal:{PERSON}", f"portal:{OTHER}", f"signal:{ROOM}"
    for gid, rm, extra in (
        ("own-chat-claim", mine, {}),
        ("group-claim", group, {}),
        ("group-guess", group, {"part": "guess", "prediction": "Observed later",
                                "window_end": AT}),
        ("other-chat-claim", theirs, {}),
        ("other-chat-grade", theirs, {"part": "grade", "grade": "refuted"}),
        ("other-chat-disputed", theirs, {"state": "awaiting_weighing"}),
        ("lineage-other-chat", group, {
            "lineage": Lineage.of({ROW: (unresolved(theirs),)}).to_json(),
        }),
        ("other-dm-claim", f"signal:{DM}", {}),
        ("bare-dm-claim", DM, {}),
        ("bare-person-claim", PERSON, {}),
        ("unknown-room-claim", "signal:generated-unknown", {}),
    ):
        await scenario.claim(gid, identities=[PERSON], origin_room=rm, exposure="external", **extra)
    await write_edge(scenario, "other-chat-grade", "group-guess", "grades")
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(id="disp-1", unit=UNIT, kind="item"))
        await conn.execute(sa.insert(DISPUTE).values(
            graph_id="disp-1", unit=UNIT, author=OTHER, claim_id="other-chat-disputed",
            asserted_at=AT,
        ))

    claims = await claims_page(scenario, UNIT).read(
        unit=UNIT, viewer=PERSON, viewer_rooms=frozenset({("signal", ROOM)}))
    assert [claim["disputed_at"] for claim in claims] == [None] * 3
    by_id = {claim["id"]: claim for claim in claims}
    assert set(by_id) == {"own-chat-claim", "group-claim", "group-guess"}
    assert (by_id["own-chat-claim"]["origin_room"], by_id["own-chat-claim"]["dm_origin"]) == (
        "direct message", True)
    assert (by_id["group-claim"]["origin_room"], by_id["group-claim"]["dm_origin"]) == (
        group, False)
    assert by_id["group-guess"]["grade"] is None


async def test_a_part_is_told_with_the_matter_it_hangs_under_where_that_may_be_seen(scenario):
    async def note(key, days, *, under=None, room=ROOM, link=None, **fields):
        await scenario.claim(key, **{
            "part": "situation", "sort": "plan", "identities": [PERSON], "exposure": "external",
            "origin_room": f"signal:{room}", "asserted_at": AT + timedelta(days=days), **fields})
        if under:
            await write_edge(
                scenario, key, under, "draws_on", **{"exposure": "external", **(link or {})})

    await note("dinner-first", 0, state="superseded")
    await note("dinner", 1, replaces="dinner-first")
    await scenario.item("private", room=DM, dm=True, person=OTHER, exposure="external")
    await note("private-matter", 1, room=DM)
    await note("over", 1, valid_to=AT)
    await note("under-private", 2, under="private-matter")
    await note("under-over", 3, under="over")
    await note("names", 5, under="dinner-first")
    await note("question", 4, under="names")
    await note("premise", 6, under="dinner", part="fact", sort=None)
    # A link the reader may not see says nothing of the two they may.
    for key, link in {
        "by-internal": {"exposure": "internal"}, "by-operator": {"exposure": "operator"},
        "by-private": {"origin_room": f"signal:{DM}"},
    }.items():
        await note(key, 0, under="dinner", link=link)
    read = claims_page(scenario, UNIT).read
    asked = {"unit": UNIT, "viewer": PERSON, "viewer_rooms": frozenset({("signal", ROOM)})}
    under = {claim["id"]: claim["under"] for claim in await read(**asked)}
    assert "private-matter" not in under
    assert {key: matter for key, matter in under.items() if matter} == {"names": "dinner"}
    newest = [claim["id"] for claim in await read(**asked, newest=3)]
    assert newest == ["premise", "dinner", "names"], "a matter is not cut off its newest part"


async def test_no_claim_is_shown_when_a_room_holder_cannot_be_read(scenario):
    class Down(IdentityAccess):
        async def direct_holder(self, platform, address):
            raise TimeoutError

    await scenario.claim("group-claim", identities=[PERSON], origin_room=f"signal:{ROOM}",
                         exposure="external")
    _, access = managed_member_access(scenario.persons, Down, policy=scenario.policy)
    with pytest.raises(RetrievalUnavailableError):
        await claims_page(scenario, UNIT, access).read(
            unit=UNIT, viewer=PERSON, viewer_rooms=frozenset({("signal", ROOM)}))
