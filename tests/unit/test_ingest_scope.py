"""The room gate: a conversation absent from policy.toml is never recorded.

The placement is the point. The ROOM is enforced before the audit write, so a
denied conversation leaves no trace; the SENDER is enforced at the point of
answering, so an unrecognised sender in an ALLOWED room is still audited —
which is exactly what `nora persons pending` reads.
"""

import dataclasses
from pathlib import Path

import pytest

from nora.domain.lineage import PORTAL
from nora.domain.models import NormalizedMessage
from nora.ingest.policy import TriggerTextPolicy
from nora.ingest.stages import scope
from nora.obs.metrics import Metrics
from nora.obs.tracing import TRACE_KIND, span
from nora.policy import Conversation, Policy, load_policy
from tests.unit import test_ingest_pipeline as pipelines

ALLOWED = "Lf2L9zqeNUahRsOz6BA+sTB8aWfbuvqu9vOhpvmJi34="

pytestmark = pytest.mark.asyncio


@pytest.fixture
def policy(tmp_path):
    p = tmp_path / "policy.toml"
    p.write_text(
        'default = "deny"\n[[conversations]]\nplatform = "signal"\n'
        f'id = "{ALLOWED}"\nlabel = "allowed"\npersons = ["miles"]\n'
    )
    return load_policy(Path(p))


def _msg(conversation_id, platform="signal", conversation_type="group", sender="+852111"):
    return NormalizedMessage(
        platform, conversation_id, conversation_type, sender, "Miles", 1, "hi", {}
    )


async def test_an_allowlisted_conversation_continues(policy):
    metrics = Metrics()
    admitted = await scope.run(
        message=_msg(ALLOWED), policy=policy, metrics=metrics,
    )
    assert admitted is True
    assert metrics.get("nora_denied_conversations_total", platform="signal") == 0


async def test_an_unlisted_conversation_is_refused_and_counted(policy):
    """Counted, not silent: 'she stopped answering in that group' has to be
    answerable without attaching a debugger (R-5)."""
    metrics = Metrics()
    admitted = await scope.run(
        message=_msg("some-other"), policy=policy, metrics=metrics,
    )
    assert admitted is False
    assert metrics.get("nora_denied_conversations_total", platform="signal") == 1


async def test_the_same_id_on_another_platform_is_a_different_room(policy):
    metrics = Metrics()
    refused = await scope.run(
        message=_msg(ALLOWED, platform="telegram"), policy=policy, metrics=metrics,
    )
    assert refused is False


@pytest.mark.parametrize(("platform", "room"), [
    ("signal", ALLOWED), ("signal", "+85200000001"), ("whatsapp", "85200000011@s.whatsapp.net"),
    ("telegram", "424242"),
])
async def test_a_private_message_is_never_recorded_even_in_a_listed_room(
    policy, platform, room, caplog,
):
    """A listed room may be viewed by others in its unit, so nothing private goes into one,
    also where the address form is one policy.toml's own check does not know."""
    metrics = Metrics()
    dm = _msg(room, platform=platform, conversation_type="dm", sender="+85200000001")
    assert await scope.run(message=dm, policy=policy, metrics=metrics) is False
    assert metrics.get("nora_denied_conversations_total", platform=platform) == 1
    assert "private message" in caplog.text
    assert room not in caplog.text and "+85200000001" not in caplog.text


@pytest.mark.parametrize(("platform", "kind", "named"), [
    ("signal", "dm", False), (PORTAL, "group", False), ("signal", "group", True)])
async def test_a_private_messages_trace_does_not_name_its_chat(
    exported_spans, platform, kind, named,
):
    pipeline = pipelines._pipeline(
        persons=pipelines._known_persons(), policy=TriggerTextPolicy("nora.000"),
        spawn=lambda c: c.close(), allowlist=pipelines._policy_of())
    message = dataclasses.replace(
        pipelines._msg(), platform=platform, conversation_id="+85200000001",
        conversation_type=kind)
    with span("kept", **{TRACE_KIND: "generation"}):  # an ingest alone is exported only on error
        await pipeline.run(message=message)
    spans = exported_spans.get_finished_spans()
    assert "ingest" in {s.name for s in spans}
    assert ("+85200000001" in str([dict(s.attributes or {}) for s in spans])) is named


async def test_a_group_line_on_the_portal_is_refused_and_its_person_not_logged(caplog):
    """A portal line comes through Nora's API alone: ingest admits none, even where a portal
    room exists for the person it would name."""
    room = Conversation("signal", frozenset({ALLOWED}), frozenset({"miles"}),
                        primary_id=ALLOWED, unit="fixture-unit")
    policy = Policy((room,), _primary="fixture-unit", _by_id={("signal", ALLOWED): room})
    assert policy.conversation(PORTAL, "fixture-person") is not None
    metrics = Metrics()

    line = _msg("fixture-person", platform=PORTAL, sender="fixture-person")

    assert await scope.run(message=line, policy=policy, metrics=metrics) is False
    assert metrics.get("nora_denied_conversations_total", platform=PORTAL) == 1
    assert "fixture-person" not in caplog.text
