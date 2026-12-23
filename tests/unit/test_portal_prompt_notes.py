"""What a portal turn notes of its prompt, for the check that keeps private words out of a group's
matter (docs/design/cognition/boundaries.md «Scope»)."""

from __future__ import annotations

from dataclasses import replace

import pytest

from nora.domain.asked_about import AskedAbout
from nora.domain.models import DeliveryStatus, NormalizedMessage, TagContext, TranscriptRow
from nora.engagement.portal_records import note_prompt
from nora.memory import kept_here_corpus
from nora.memory.app.act_scope import ActAuthority, act_event, pass_answered

ASKED_AT = 5


def _line(body: str, ts: int, *, hers: bool = True,
          status: DeliveryStatus = DeliveryStatus.SENT) -> TranscriptRow:
    return TranscriptRow(id=ts, sender_id="nora" if hers else "ada", sender_name=None, ts=ts,
                         body=body, is_nora=hers, delivery_status=status, raw_json="{}")


def _ctx(*rows: TranscriptRow, found: AskedAbout | None = None) -> TagContext:
    message = NormalizedMessage("portal", "ada", "dm", "ada", None, ASKED_AT, "Fixture yes", {})
    return TagContext("tag-1", message, None, rows, 0.0, asked_about=found)


@pytest.mark.parametrize("other", [
    pytest.param(_line("Fixture later", ASKED_AT + 1), id="before the request"),
    pytest.param(_line("Fixture theirs", ASKED_AT - 1, hers=False), id="only hers"),
    pytest.param(_line("Fixture unsent", ASKED_AT - 1, status=DeliveryStatus.FAILED),
                 id="only sent")])
def test_the_line_a_request_answers_is_her_last_sent_one_before_it(other):
    with act_event("pass-1", ActAuthority("unit")):
        note_prompt(_ctx(_line("Fixture first", 1), _line("Fixture proposal", 2), other))

        assert pass_answered() == "Fixture proposal"
        assert {"Fixture first", "Fixture proposal", other.body} <= kept_here_corpus()


def test_the_words_of_what_was_asked_about_are_noted_too():
    with act_event("pass-1", ActAuthority("unit")):
        note_prompt(_ctx(found=AskedAbout(text="Fixture belief", graph_id="claim:fixture")))

        assert kept_here_corpus() == {"Fixture belief"} and pass_answered() is None


def test_the_name_beside_an_earlier_line_is_noted_with_it():
    with act_event("pass-1", ActAuthority("unit")):
        note_prompt(_ctx(replace(_line("Fixture asked", 1, hers=False), about="Fixture matter")))

        assert kept_here_corpus() == {"Fixture asked", "Fixture matter"}
