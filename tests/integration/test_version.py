"""«你而家咩version」 — end to end, from a real inbound Signal event (DEC-97).

WHY THIS IS NOT A DIRECT CALL TO THE TOOL
-----------------------------------------
`tests/test_version_tool.py` calls the closure and asserts its payload. That
proves the tool; it proves nothing about whether a message asking the question
can REACH it. Everything between — the parser, the ingest pipeline, the trigger
gate, the engagement pipeline, `ToolRegistry.build`, `ReplyGuard`'s R-7
default-deny (which vetoes any tool absent from `NATIVE_TOOL_BUDGETS`, and
would veto this one if the table entry were missing), `Deliverer`'s audit-first
write and the R-6/R-18 guards — is real here, and every one of them is a place
the capability could be wired and still not work.

The MODEL is the scripted double, as everywhere else in this suite: it replays
the tool calls against the REAL tools and the REAL guards. What is asserted is
therefore "the answer she sends comes from the stamp", not "the model chose to
call `version_list` or `version_read`", which the tool_selection corpus measures
against a live model, not a scripted one.
"""

from __future__ import annotations

import json

from nora.agent.registry import ToolRegistry
from nora.agent.tool_deps import (
    RuntimeDeps,
    ToolCollaborators,
)
from nora.domain.models import DeliveryStatus
from nora.infra.version import VersionManifest
from nora.testing import ScriptedTurn, group_event
from tests.builders import HONG_KONG

STAMP = {
    "version": "V3",
    "versions": [
        {"version": "V3", "released": "2026-08-11",
         "notes": "You can ask her which version she is running.",
         "changes": ["feat(version): a baked build stamp"]},
        {"version": "V2", "released": "2026-07-01", "notes": "Reminders."},
    ],
}


def _registry(tmp_path, payload=None) -> ToolRegistry:
    """A production `ToolRegistry` with a real stamp on disk — the one
    collaborator this scenario needs answering `ok`. Everything else in it stays
    inert, exactly as the offline pipeline builds it."""
    path = tmp_path / "version.json"
    path.write_text(json.dumps(payload if payload is not None else STAMP),
                    encoding="utf-8")
    return ToolRegistry(
            zone=HONG_KONG,
            collaborators=ToolCollaborators(runtime=RuntimeDeps(versions=VersionManifest(path))),
        )


def _asks_and_answers(*, which: str | None = None, reply: str) -> list[ScriptedTurn]:
    args = {} if which is None else {"version": which}
    tool = "version_list" if which is None else "version_read"
    return [ScriptedTurn(
        tool_calls=[(tool, args), ("message_send", {"text": reply})],
        final_text=reply,
    )]


async def test_asked_which_version_she_answers_from_the_baked_stamp(
    harness_factory, tmp_path,
):
    h = await harness_factory(
        script=_asks_and_answers(reply="而家 V3，可以問返我自己版本"),
        tool_registry=_registry(tmp_path),
    )

    await h.handler.on_event(group_event(body="nora.000 你而家咩version"))
    await h.drain()

    assert h.sink.texts == ["而家 V3，可以問返我自己版本"]
    # The list read the stamped history; without this the assertion above
    # would pass on a scripted reply the guard had vetoed the tool for (R-7).
    assert h.metrics.get("nora_tool_calls_total", tool="version_list", status="ok") == 1
    assert h.metrics.get("nora_guard_vetoes_total", rule="R-7") == 0
    nora_rows = [r for r in await h.store.recent(conversation_id="g1", limit=10)
                 if r.is_nora]
    assert len(nora_rows) == 1
    assert nora_rows[0].delivery_status is DeliveryStatus.SENT


async def test_asked_what_was_in_an_earlier_version_she_reads_that_one(
    harness_factory, tmp_path,
):
    h = await harness_factory(
        script=_asks_and_answers(which="V2", reply="V2 嗰陣加咗提醒"),
        tool_registry=_registry(tmp_path),
    )

    await h.handler.on_event(group_event(body="nora.000 V2 有咩?"))
    await h.drain()

    assert h.sink.texts == ["V2 嗰陣加咗提醒"]
    assert h.metrics.get("nora_tool_calls_total", tool="version_read", status="ok") == 1


async def test_an_unstamped_build_reaches_her_as_unavailable_not_as_nothing(
    harness_factory,
    tmp_path,
):
    """The R-27 half, end to end. The registry is the one the offline pipeline
    builds by default — no stamp anywhere — and what must arrive at the model is
    «I can't check», never «there are no versions»."""
    h = await harness_factory(
        script=_asks_and_answers(reply="唔肯定自己而家咩version"),
        tool_registry=ToolRegistry(
            zone=HONG_KONG,
            collaborators=ToolCollaborators(
                runtime=RuntimeDeps(versions=VersionManifest(tmp_path / "none.json"))
            ),
        ),
    )

    await h.handler.on_event(group_event(body="nora.000 你而家咩version"))
    await h.drain()

    assert h.sink.texts == ["唔肯定自己而家咩version"]
    assert h.metrics.get("nora_tool_calls_total", tool="version_list", status="unavailable") == 1
    assert h.metrics.get("nora_tool_calls_total", tool="version_list", status="nothing_found") == 0


async def test_an_unrecorded_version_is_nothing_found_end_to_end(
    harness_factory, tmp_path,
):
    """The other side of the same distinction, so the pair cannot both be
    satisfied by one status: here the readable manifest has no V9 entry."""
    h = await harness_factory(
        script=_asks_and_answers(which="V9", reply="冇 V9 呢個版本"),
        tool_registry=_registry(tmp_path),
    )

    await h.handler.on_event(group_event(body="nora.000 V9 有咩?"))
    await h.drain()

    assert h.metrics.get(
        "nora_tool_calls_total", tool="version_read", status="nothing_found") == 1
    assert h.metrics.get(
        "nora_tool_calls_total", tool="version_read", status="unavailable") == 0
