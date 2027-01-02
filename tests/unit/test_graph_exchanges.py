from collections import Counter
from itertools import accumulate, pairwise

from nora.memory.domain.exchanges import exchanges
from tests.builders import HONG_KONG


def test_exchange_boundaries_on_a_measured_fixture():
    # Five short messages, then a quiet gap and a 25-message burst.
    gap_seconds = (1,) * 4 + (601, 600) + (1,) * 23
    timestamps = list(accumulate(gap_seconds, initial=0))
    measured = Counter(later - earlier for earlier, later in pairwise(timestamps))
    assert measured == {1: 27, 600: 1, 601: 1}

    episodes = list(exchanges((at * 1000, index) for index, at in enumerate(timestamps)))
    assert episodes == [list(range(5)), list(range(5, 29)), [29]]


def test_citation_and_about_resolve_only_handles_rendered_in_the_pass():
    from nora.memory import ActAuthority
    from nora.memory.adapters.tools.intentions import resolve_operation_handles
    from nora.memory.app.act_scope import act_event, graph_handles

    identity = "a" * 64
    with act_event("fixture", ActAuthority("fixture"), shown=frozenset({identity})):
        operation = {"about": ["a"], "citations": ["a"]}
        assert resolve_operation_handles(operation, zone=HONG_KONG) == operation
        assert graph_handles({identity}) == {identity: "a"}
        resolved = resolve_operation_handles(operation, zone=HONG_KONG)
        assert resolved == {"about": [identity], "citations": [identity]}
        linked = {"about": [{"target": "[a]"}], "rests_on": ["[a]"]}
        assert resolve_operation_handles(linked, zone=HONG_KONG) == {
            "about": [{"target": identity}], "rests_on": [identity],
        }
        assert resolve_operation_handles({"about": ["aa"]}, zone=HONG_KONG) == {"about": ["aa"]}
        assert resolve_operation_handles({"citations": ["[aa]", "[[a]]", "[a", "m21"]},
                                         zone=HONG_KONG) == {
            "citations": ["aa", "[a]", "[a", "m21"],
        }
        assert resolve_operation_handles({"op": "close", "closing_evidence": "a"},
                                         zone=HONG_KONG) == {
            "op": "close", "closing_evidence": identity,
        }


def test_a_trigger_resolves_the_place_or_watched_entity_it_was_shown():
    """An unresolved handle was stored as it stood and matched nothing."""
    from nora.memory import ActAuthority
    from nora.memory.adapters.tools.intentions import resolve_operation_handles
    from nora.memory.app.act_scope import act_event, graph_handles

    def trigger(about, family, *where):
        return {"trigger": {"kind": "condition", "form": "item_match", "value": {
            "family": family, "about": about, "kind": "any", "where": list(where)}}}

    home = "a" * 64
    with act_event("fixture", ActAuthority("fixture"), shown=frozenset({home})):
        handle = graph_handles({home})[home]
        assert resolve_operation_handles(trigger(
            "person", "presence", {"field": "place", "op": "equals", "value": f"[{handle}]"},
        ), HONG_KONG) == trigger(
            "person", "presence", {"field": "place", "op": "equals", "value": home})
        assert resolve_operation_handles(trigger(handle, "watch"), HONG_KONG) == trigger(
            home, "watch")
        network = trigger(handle, "social", {"field": "network", "op": "equals", "value": handle})
        assert resolve_operation_handles(network, zone=HONG_KONG) == network


def test_a_graph_handle_is_never_digits_only():
    from nora.memory import graph_handles

    ids = {"123a" + "0" * 60, "4" * 64, "123"}
    handles = graph_handles(ids)
    assert handles.keys() == ids
    assert len(set(handles.values())) == len(ids)
    assert all(handle and not handle.isdigit() for handle in handles.values())
