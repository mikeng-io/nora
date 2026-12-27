"""Who may open a line of a live call: the person by a press, and the call host by its name. No
client the person let in and no other service of Nora's own. Generated placeholders."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from nora.calls.adapters.door import DoorCalls
from nora.calls.adapters.offers import CallOfferItem, call_offers_route
from nora.calls.adapters.pass_line import PassLines
from nora.domain.api import Caller, CallerKind, ContractName, ServiceRegistration

SESSION = Caller(CallerKind.PERSON, person_id="ada", session_id="generated-session")
CLIENT = Caller(CallerKind.PERSON, person_id="ada", client_sign_in_id="generated-client",
                kinds=frozenset({"media.upload"}))
WHOLE_CLIENT = Caller(CallerKind.PERSON, person_id="ada", client_sign_in_id="generated-client")
OFFER = CallOfferItem(id="call", provider="Generated", knows_faces=False, quiet_seconds=30,
                      longest_seconds=600)


async def _yes(_person: str) -> bool:
    return True


@pytest.mark.parametrize(("caller", "may"), [
    (SESSION, True), (CLIENT, False), (WHOLE_CLIENT, False),
    (Caller(CallerKind.PERSON, person_id="ben", session_id="generated-session"), False)])
async def test_only_the_person_in_their_own_session_may_call(caller, may) -> None:
    door = DoorCalls(OFFER, frozenset({"ada"}), _yes, session=None)
    assert await door.route().may_open(caller) is may
    offers = await call_offers_route(OFFER, may_call=door.may_call).list_handler(
        SimpleNamespace(caller=caller))
    assert [item.id for item in offers.payload.items] == (["call"] if may else [])


@pytest.mark.parametrize(("collections", "may"), [
    (frozenset({"voice.live-passes"}), True), (frozenset({"voice.calls"}), False),
    (frozenset(), False), (None, False)])
async def test_a_service_opens_a_pass_only_where_its_registration_names_it(
        collections, may) -> None:
    parts: Any = None
    service = ServiceRegistration(name="generated", contracts=frozenset({ContractName.VOICE}),
                                  collections=collections)
    assert await PassLines(parts, parts, model="").route().may_open(
        Caller(CallerKind.SERVICE, service=service)) is may
