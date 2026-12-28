"""What the ledger of a turn that ends leaves to do for its mark."""

from __future__ import annotations

from typing import Any

import pytest

from nora.app.turn_access import closing
from nora.engagement.stages.indicate import ACK, DONE, GAVE_UP


def _act(op: str, emoji: str = "", *, remove: bool = False, state: str = "confirmed") -> Any:
    return {"op": op, "state": state, "request": {"emoji": emoji, "remove": remove}}


SEEN, GONE, WARNED = _act("react", ACK), _act("react", ACK, remove=True), _act("react", GAVE_UP)


@pytest.mark.parametrize(("ledger", "clear", "gave_up"), [
    ([], False, False),
    ([_act("react", ACK, state="rejected")], False, False),
    ([_act("react", ACK, state="started")], True, True),
    ([SEEN], True, True),
    ([SEEN, GONE], False, True),
    ([SEEN, _act("react", ACK, remove=True, state="uncertain")], True, True),
    ([SEEN, GONE, WARNED], False, False),
    ([SEEN, GONE, _act("react", GAVE_UP, state="started")], False, True),
    ([SEEN, _act("send", state="rejected")], True, True),
    ([SEEN, _act("send", state="started")], True, False),
    ([SEEN, _act("send", state="uncertain")], True, False),
    ([SEEN, _act("send")], True, False),
    ([SEEN, _act("poll")], True, False),
    ([SEEN, _act("send"), GONE, _act("react", DONE)], False, False),
    ([SEEN, GONE, _act("react", "\N{THUMBS UP SIGN}", state="uncertain")], False, False),
    ([SEEN, GONE, SEEN], False, False),  # she answered with the same sign
])
def test_what_is_left_of_a_mark(ledger, clear, gave_up):
    assert closing(ledger) == (clear, gave_up)
    assert closing(ledger, may=False) == (clear, False)
