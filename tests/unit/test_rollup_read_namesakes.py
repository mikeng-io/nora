"""`rollup_read` with two people in one room who share a name.

`ambiguous` must offer each of them by something that, named again, resolves
to that person alone (`nora.agent.room.tell_apart`): their full name or an
alias when one is theirs alone. In a Cognition session, a person with no such
name is offered by their person id, which the tool then accepts; on a tag
turn no tool hands the model a person id (instagram-adoption/social.md), so the
answer is a bare `ambiguous` and she asks. Two identical names in `could_be`
give the model nothing to ask with.

The store is a fake that records the subjects it was asked for: the
resolution happens before any read. Rooms and people are placeholders.
"""

from __future__ import annotations

from datetime import UTC, datetime

from nora.agent.room import tell_apart
from nora.infra.transit import TransitClient
from nora.persons import load_persons
from nora.policy import load_policy
from nora.testing import FakeRosterSource

NOW = datetime(2026, 9, 30, 4, 0, tzinfo=UTC)

_POLICY = '''
default = "deny"

[[conversations]]
platform = "signal"
id = "group-1"
label = "Room"
persons = ["a", "b", "c"]
unit = "friends"
'''

# Two of them are called Ada: one has a last name, the other nothing else.
_IDENTITY = '''
[persons.a]
name = "Ada"
[[persons.a.signal]]
phone = "+85200000001"

[persons.b]
name = "Ada"
first_name = "Ada"
last_name = "Wong"
[[persons.b.signal]]
phone = "+85200000002"

[persons.c]
name = "Ben"
aliases = ["Benny"]
[[persons.c.signal]]
phone = "+85200000003"
'''

_UNREACHABLE = TransitClient(
    kmb_base_url="http://127.0.0.1:1", mtr_schedule_url="http://127.0.0.1:1/s",
    mtr_routes_url="http://127.0.0.1:1/r.csv", timeout_seconds=0.5,
)
_ROSTER = FakeRosterSource(groups={"group-1": (
    frozenset({"+85200000001"}), frozenset({"+85200000002"}), frozenset({"+85200000003"}),
)})


def _world(tmp_path):
    (tmp_path / "policy.toml").write_text(_POLICY)
    (tmp_path / "identity.toml").write_text(_IDENTITY)
    return load_policy(tmp_path / "policy.toml"), load_persons(tmp_path / "identity.toml")


def test_tell_apart_prefers_a_name_that_is_theirs_alone(tmp_path):
    _, persons = _world(tmp_path)
    people = list(persons.by_person.values())
    a, b, _c = people
    assert tell_apart([a, b], people, by_id=True) == ["a", "Ada Wong"]
    assert tell_apart([a, b], people, by_id=False) == [None, "Ada Wong"]
