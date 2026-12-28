"""What a turn's own record says of a run that ended late in its time."""

from __future__ import annotations

import pytest

from nora.agent.reply_access import TIMED_OUT, ReplyAccess
from nora.engagement.run_again import RunAgain
from nora.obs.metrics import Metrics


@pytest.mark.parametrize(("stopped", "spent", "ends"), [
    (False, 0.6, TIMED_OUT),
    (False, 0.4, "handler_error"),
    (True, 0.6, "handler_error"),  # by a stop, and so to be run again
])
def test_only_a_run_that_failed_by_itself_late_has_used_up_its_time(stopped, spent, ends):
    permit = ReplyAccess(None, platform="signal", conversation_id="room", metrics=Metrics())
    run = RunAgain(permit, durable=True)
    run.cut_off = stopped
    run.end({"value": "handler_error"}, spent)
    assert run.disposition("handler_error") == ends
