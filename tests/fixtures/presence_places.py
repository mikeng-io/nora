"""Registered saved-place fixtures with one explicit observing unit."""

from dataclasses import replace

from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.item_registration import RegistrationScope, SqlItemRegistration
from nora.infra.sql.presence import PresenceStore
from nora.persons import Life360Membership
from nora.policy import Conversation, Policy
from tests.infra.test_item_registration import _FixedRevisions

PLACE_UNIT = "generated-place-unit"


def registered_place_store(engine, people, *, room, person, circles):
    supplied = replace(people, life360=tuple(
        Life360Membership(person, "generated-member", circle) for circle in circles
    ))
    conversation = Conversation(
        "signal", frozenset({room}), frozenset({person}), primary_id=room, unit=PLACE_UNIT,
    )
    policy = Policy((conversation,), _by_id={("signal", room): conversation})
    registration = SqlItemRegistration(RegistrationScope(policy, supplied), _FixedRevisions())
    return PresenceStore(
        engine, registration=registration, aggregate_graph=SqlCognitiveGraph(engine),
    )
