"""The portal shows a person only claims from rooms known to be shared, or from their own DM."""
from dataclasses import replace
from uuid import NAMESPACE_DNS, uuid5

import sqlalchemy as sa
from aiohttp import web

from nora.access import IdentityAccess
from nora.agent.egress import scan_reply
from nora.domain.lineage import ROW, Lineage, unresolved
from nora.infra.sql.audit import SqlRecordStore
from nora.infra.sql.cognitive_graph_schema import DISPUTE, REGISTRY
from nora.memory import wire
from nora.web.api import register_web_routes
from nora.web.memory import build_memory_payload
from tests.doctrine_helpers import build_test_doctrine_store
from tests.infra.test_retrieval_scope import AT, DM, OTHER, PERSON, ROOM, UNIT, write_edge
from tests.infra.test_retrieval_scope import scenario as scenario


async def test_portal_shows_own_dm_and_group_claims_but_hides_other_and_unknown_dms(scenario):
    person_dm = str(uuid5(NAMESPACE_DNS, "retrieval.direct.person"))
    unknown_dm = str(uuid5(NAMESPACE_DNS, "retrieval.direct.unknown"))
    persons = replace(
        scenario.persons, index={**scenario.persons.index, ("signal", person_dm): PERSON},
    )
    access = IdentityAccess(file_persons=persons, file_policy=scenario.policy)

    withdrawn_dm = str(uuid5(NAMESPACE_DNS, "retrieval.direct.withdrawn"))
    for gid, rm, who, extra in (
        ("person-dm-msg", person_dm, PERSON, {}), ("other-dm-msg", DM, OTHER, {}),
        ("unknown-dm-msg", unknown_dm, OTHER, {}),
        ("withdrawn-dm-msg", withdrawn_dm, OTHER, {"hidden_at": int(AT.timestamp() * 1000)}),
    ):
        await scenario.item(gid, room=rm, dm=True, person=who, exposure="external", **extra)
    for gid, rm, extra in (
        ("own-dm-claim", f"signal:{person_dm}", {}),
        ("group-claim", f"signal:{ROOM}", {}),
        ("group-guess", f"signal:{ROOM}", {"part": "guess", "prediction": "Observed later",
                                           "window_end": AT}),
        ("other-dm-claim", f"signal:{DM}", {}),
        ("other-dm-grade", f"signal:{DM}", {"part": "grade", "grade": "refuted"}),
        ("other-dm-disputed", f"signal:{DM}", {"state": "awaiting_weighing"}),
        ("lineage-other-dm", f"signal:{ROOM}", {
            "lineage": Lineage.of({ROW: (unresolved(f"signal:{DM}"),)}).to_json(),
        }),
        ("unknown-dm-claim", f"signal:{unknown_dm}", {}),
        ("withdrawn-dm-claim", f"signal:{withdrawn_dm}", {}),
        ("bare-dm-claim", DM, {}),
    ):
        await scenario.claim(gid, identities=[PERSON], origin_room=rm, exposure="external", **extra)
    await write_edge(scenario, "other-dm-grade", "group-guess", "grades")
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(id="disp-1", unit=UNIT, kind="item"))
        await conn.execute(sa.insert(DISPUTE).values(
            graph_id="disp-1", unit=UNIT, author=OTHER, claim_id="other-dm-disputed",
            asserted_at=AT,
        ))

    [account] = await build_memory_payload(
        persons=persons, person_id=PERSON, screen=scan_reply,
        profile=wire.subject_claims(scenario.engine, access=access).read,
        profile_scopes_of=lambda _: ((UNIT, "generated-workspace"),),
        rooms_of=lambda _: frozenset({("signal", ROOM)}),
    )
    assert set(account) == {"unit", "lines", "disputes"}
    assert account["disputes"] == []
    by_id = {line["id"]: line for line in account["lines"]}
    assert set(by_id) == {"own-dm-claim", "group-claim", "group-guess"}
    assert by_id["own-dm-claim"]["origin"] == "direct message"
    assert by_id["group-claim"]["origin"] == f"signal:{ROOM}"
    assert by_id["group-guess"]["verdict"] is None


async def test_portal_memory_is_unavailable_when_a_room_holder_cannot_be_read(
    scenario, aiohttp_client, tmp_path,
):
    class Down(IdentityAccess):
        async def direct_holder(self, platform, address):
            raise TimeoutError

    await scenario.claim("group-claim", identities=[PERSON], origin_room=f"signal:{ROOM}",
                         exposure="external")
    access = Down(file_persons=scenario.persons, file_policy=scenario.policy)
    app = web.Application()
    register_web_routes(
        app, store=SqlRecordStore(scenario.engine), persons=scenario.persons, started_at=0.0,
        presence=None, presence_circles=(), skills_dir=tmp_path,
        doctrine_store=build_test_doctrine_store(),
        profile=wire.subject_claims(scenario.engine, access=access).read,
        profile_scopes_of=lambda _: ((UNIT, "generated-workspace"),),
        rooms_of=lambda _: frozenset({("signal", ROOM)}),
    )
    client = await aiohttp_client(app)
    response = await client.get("/app/v1/memory", params={"personId": PERSON})
    assert response.status == 503
    assert (await response.json())["status"] == "unavailable"
