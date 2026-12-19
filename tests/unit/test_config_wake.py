"""`[cognition.wake]`: what loads, what it becomes and what refuses to start."""

import tomllib
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from nora.app.wake_poller import wake_policy
from nora.config import CognitionConfig
from nora.infra.sql import graph_query_prepare


def cognition(text):
    return CognitionConfig(**tomllib.loads(text).get("cognition", {}))


def test_no_wake_section_leaves_one_default_rule():
    policy = wake_policy(CognitionConfig())
    assert policy.source_rules == {} and policy.emission.rules == {}
    assert policy.rule_for("messages", "signal")[0] == "default"


def test_the_template_keeps_the_default_behaviour(example_config):
    policy = wake_policy(example_config.cognition)
    assert set(policy.source_rules) == {"aggregate_crossing"}
    assert policy.rule_for("aggregate_crossing")[1].disposition == "ride_along"


def test_rules_reach_the_policy_both_evaluators_use():
    policy = wake_policy(cognition("""
        [cognition]
        timezone = "America/New_York"
        [cognition.wake.sources."social_item:instagram"]
        disposition = "ordinary"
        batch_min = 1
        quiet_seconds = 600
        source_cooldown_seconds = 1800
        daily_wake_cap = 4
        [cognition.wake.emission.activity_event]
        session_began = "record_only"
        session_ended = "ordinary"
    """))
    key, rule = policy.rule_for("social_item", "instagram")
    assert key == "social_item:instagram"
    assert (rule.batch_min, rule.quiet_seconds, rule.source_cooldown_seconds,
            rule.daily_wake_cap, rule.sweep_seconds) == (1, 600, 1800, 4, None)
    assert policy.emission.disposition("activity_event", "steam", "session_began") == "record_only"
    assert policy.emission.disposition("activity_event", "steam", "session_ended") == "ordinary"
    assert datetime(2026, 1, 1, tzinfo=UTC).astimezone(policy.zone).hour == 19


@pytest.mark.parametrize(("table", "line", "message"), [
    ("sources.activity_event", "quiet_seconds = 5", "disposition"),
    ("sources.activity_event", 'disposition = "urgent"', "disposition"),
    ("sources.activity_event", 'disposition = "ordinary"\ntypo = 1', "typo"),
    ("sources.activity_event", 'disposition = "ordinary"\ndaily_wake_cap = 0', "daily_wake_cap"),
    ("sources.activity_event", 'disposition = "ordinary"\nquiet_seconds = inf', "quiet_seconds"),
    ('sources."activity_event:"', 'disposition = "ordinary"', "is not source"),
    ('sources."a:b:c:d"', 'disposition = "ordinary"', "is not source"),
    ("sources.default", 'disposition = "ordinary"', "default rule"),
    ("sources.aggregate_crossing", 'disposition = "ordinary"', "DEC-279"),
    ("sources.social_item", 'disposition = "urgent_capable"', "passive feed"),
    ("emission.messages", 'edited = "record_only"', "DEC-233"),
    ("emission.aggregate_crossing", 'stay = "ordinary"', "DEC-279"),
    ("emission.activity_event", 'session_ended = "urgent"', "urgency"),
    ("emission.activity_event", 'session_ended = "wake"', "session_ended"),
    ("emission.presence_event", 'trip_began = "ignore"', "record_only"),
    ('emission."a:b:c"', 'x = "ordinary"', "is not source"),
])
def test_a_rule_that_cannot_hold_refuses_to_load(table, line, message):
    with pytest.raises(ValidationError, match=message):
        cognition(f"[cognition.wake.{table}]\n{line}")


@pytest.mark.parametrize(("text", "refused"), [
    ('[cognition.wake.emission.social_item]\nstory_frame = "record_onyl"\n', "record_only"),
    ('[cognition.wake.emission.messages]\nsent = "record_only"\n', "person-authored"),
    ("cognition = 1\n", "invalid"),
    ('[cognition.wake.emission.social_item]\nstory_frame = "record_only"\n', None),
])
def test_preparation_refuses_an_invalid_wake_section_before_the_database(
    tmp_path, monkeypatch, text, refused,
):
    config = tmp_path / "config.toml"
    config.write_text(text)
    prepared = []

    def prepare(url, *, reader_indexes, emission):
        prepared.append(emission.rules)
        return 0.0, 0.0, 0.0, 0.0, 0

    monkeypatch.setattr(graph_query_prepare, "prepare_graph_query_schema", prepare)
    monkeypatch.setenv("DATABASE_URL", "postgresql://generated.invalid/none")
    monkeypatch.setattr("sys.argv", ["graph_query_prepare", "--config", str(config)])
    if refused is None:
        graph_query_prepare.main()
        assert prepared == [{"social_item": {"story_frame": "record_only"}}]
        return
    with pytest.raises(SystemExit, match=refused) as exit_:
        graph_query_prepare.main()
    assert str(config) in str(exit_.value) and prepared == []
