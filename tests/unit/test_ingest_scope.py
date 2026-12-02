"""The room gate: a conversation absent from policy.toml is never recorded.

The placement is the point. The ROOM is enforced before the audit write, so a
denied conversation leaves no trace; the SENDER is enforced at the point of
answering, so an unrecognised sender in an ALLOWED room is still audited —
which is exactly what `nora persons pending` reads.
"""

from pathlib import Path

import pytest

from nora.access import IdentityAccess
from nora.domain.models import NormalizedMessage
from nora.ingest.stages import scope
from nora.persons import Persons
from nora.policy import load_policy
from nora.testing.metrics import metric_readback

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


PERSONS = Persons(by_person={}, index={("whatsapp", "+852111"): "miles"})


def _access(persons, policy):
    return IdentityAccess.for_files(persons=persons, policy=policy)


def _msg(conversation_id, platform="signal", conversation_type="group", sender="+852111"):
    return NormalizedMessage(
        platform, conversation_id, conversation_type, sender, "Miles", 1, "hi", {}
    )


async def test_an_allowlisted_conversation_continues(recorded_metrics, policy):
    metrics = metric_readback()
    admitted = await scope.run(
        message=_msg(ALLOWED), policy=policy, access=_access(PERSONS, policy), metrics=metrics,
    )
    assert admitted is True
    assert recorded_metrics.get('nora.denied.conversations', platform="signal") == 0


async def test_an_unlisted_conversation_is_refused_and_counted(recorded_metrics, policy):
    """Counted, not silent: 'she stopped answering in that group' has to be
    answerable without attaching a debugger (R-5)."""
    metrics = metric_readback()
    admitted = await scope.run(
        message=_msg("some-other"), policy=policy, access=_access(PERSONS, policy), metrics=metrics,
    )
    assert admitted is False
    assert recorded_metrics.get('nora.denied.conversations', platform="signal") == 1


async def test_the_same_id_on_another_platform_is_a_different_room(policy):
    metrics = metric_readback()
    refused = await scope.run(
        message=_msg(ALLOWED, platform="telegram"), policy=policy,
        access=_access(PERSONS, policy), metrics=metrics
    )
    assert refused is False


async def test_a_direct_message_from_somebody_not_in_identity_toml_is_never_recorded(
    recorded_metrics, policy
):
    """Operator rule: Nora never receives a message from a person
    who is not in identity.toml. Refused before the audit write, whatever
    policy.toml lists, and counted."""
    metrics = metric_readback()
    dm = _msg("85299999999@s.whatsapp.net", platform="whatsapp",
              conversation_type="dm", sender="+85299999999")
    assert await scope.run(
        message=dm, policy=policy, access=_access(PERSONS, policy), metrics=metrics) is False
    assert recorded_metrics.get('nora.denied.conversations', platform="whatsapp") == 1
