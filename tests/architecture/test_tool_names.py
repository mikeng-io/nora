"""Every tool Nora defines uses the canonical name shape."""

from __future__ import annotations

import re
from collections.abc import Mapping

import pytest

from nora.agent.catalog import entries as _catalog_entries
from nora.agent.catalog.entries import NATIVE_TOOLS
from nora.agent.catalog.model import NativeTool

#: Lower case, digits and `_`, at most 64 characters. Anthropic allows
#: `[a-zA-Z0-9_-]{1,128}` and MCP allows `.` up to 128; this is the
#: conservative intersection, so a name works under any provider.
_CHARSET = re.compile(r"^[a-z][a-z0-9_]{0,63}$")

#: The verbs: `read` a known subject, `fetch` a URL, `search` free text, `list` enumerates; the rest
#: act. A new verb is added HERE, with a PR saying why it is none of these. `query` filters an
#: interval, optionally by text, without a fixed set; `rsvp` appends the person's own response.
VERBS: tuple[str, ...] = (
    "read", "fetch", "search", "list", "create", "update", "cancel", "send",
    "query", "propose", "revise", "set_status", "rsvp",
    # Each write verb owns one basis the model may propose. Create, update and
    # cancel each name only one of the four operations on a commitment.
    "commit",
    # Nora's computer (DEC-243): the coding-agent convention, Claude Code's
    # Bash/Read/Write/Edit (and Pi's core set). `run` executes a command:
    # restricting the language is not restricting the capability, so there is
    # one runner, not a tool per language. `write` replaces a whole file and
    # `edit` swaps one exact match, two different operations none of
    # `create`/`update` names: `create` implies the thing is new, and `update` a
    # record's fields.
    "run", "write", "edit",
    # Files crossing the computer's edge. `export` moves a file OUT of the
    # workspace to a destination (a link, the room, private custody) and `import`
    # copies one IN. None of the existing verbs fits: `send` names one
    # destination of three and implies a message; `fetch` is taken for reading a
    # remote thing INTO the turn (`media_fetch`), the opposite direction of
    # `export`, and `create`/`write` name the file, not its crossing of the VM
    # boundary. The pair is Claude Code's own words for the two directions.
    "export", "import",
    # `conclude` records an explicit producer conclusion into the turn's own Record by writing only
    # the call itself, which the trace retains and the shared view projects to every later read.
    # Neither `write` nor `create` says so.
    "conclude",
    # `vote` casts or replaces her selection in someone's poll: `send` would imply a message and
    # `update` a record of hers, and the platforms name the act a vote.
    "vote",
    # Documents (ADR 0020): `publish` makes a written piece readable in the web
    # app AND is how it is revised, one act with two outcomes (a new document, or
    # the next revision of one). `create` would say the thing is always new and
    # `update` that a record's fields change; neither says that the result is now
    # for other people to open, which is the point and the reason the model must
    # be told what it may put in it.
    "publish",
    # The browser (ADR 0022): `browse` hands a whole task in a web browser to a
    # sub-agent, many page actions behind one call. `fetch` reads one known thing
    # into the turn (`web_fetch` is one page's text); `search` asks an index;
    # `run` executes a command. None names an interactive session that navigates,
    # clicks and fills, which is what the model must know it is choosing.
    "browse",
    # `dispute` (35 §2): somebody says a remembered fact is wrong, or asks her
    # to forget it. `update`/`revise` name a record's fields changing; here the
    # record stands and is CONTESTED, which the model must choose on purpose:
    # the subject's own dispute hides the line at once, anyone else's is marked
    # for weighing, and `cancel` would read as taking the memory away.
    "dispute",
    # `capture` (the scoped browser): a direct image of a task's own tab,
    # written to the workspace with provenance — no decision loop. `read`
    # reads a file that exists; `export` moves one OUT to a destination; a
    # capture is neither: it takes the thing first, which is exactly the
    # choice the model must make on purpose.
    "capture",
    # Makes catalog tools callable this turn without returning material to reason over.
    "load",
    # Starts a track.
    "play",
    # Tier 1 reversible social engagement (like/unlike/save/unsave) with no free-text egress;
    # none of update, send or publish names a reversible engagement action.
    "engage",
    # Tier 2 social relationship mutations (follow/unfollow/approve/reject) plus list_requests;
    # alters who Nora follows or who may view her account, distinct from update or create.
    "relation",
)


def _shape(verbs: tuple[str, ...] = VERBS) -> re.Pattern[str]:
    return re.compile(rf"^[a-z][a-z0-9]*(_[a-z0-9]+)*_({'|'.join(verbs)})$")


def _misnamed(tools: Mapping[str, NativeTool]) -> list[str]:
    shape = _shape()
    return sorted(
        name for name, spec in tools.items() if not spec.per_pass and not shape.fullmatch(name)
    )


def test_every_tool_name_uses_the_safe_charset() -> None:
    bad = sorted(name for name in NATIVE_TOOLS if not _CHARSET.match(name))
    assert not bad, f"tool names outside [a-z0-9_], max 64: {bad}"


def test_every_native_tool_is_named_domain_then_verb() -> None:
    new = _misnamed(NATIVE_TOOLS)
    assert not new, (
        f"{new}: a Nora tool is named <domain>_<verb> with a "
        f"verb from {VERBS} (e.g. instagram_read, room_list). Read "
        "docs/adr/0015-tool-surface-policy-v2.md before naming a tool."
    )


def test_a_misnamed_new_tool_is_actually_caught(monkeypatch: pytest.MonkeyPatch) -> None:
    """An invalid native name must fail; an SDK-owned name is exempt."""
    fake = dict(NATIVE_TOOLS)
    fake["read_instagram"] = NATIVE_TOOLS["web_fetch"]
    fake["instagram_read"] = NATIVE_TOOLS["web_fetch"]
    fake["plugin"] = NATIVE_TOOLS["skills"]
    monkeypatch.setattr(_catalog_entries, "NATIVE_TOOLS", fake)
    assert _misnamed(_catalog_entries.NATIVE_TOOLS) == ["read_instagram"]


def test_the_shape_accepts_the_pattern_and_refuses_the_rest() -> None:
    """Positive control, so a broken regex cannot pass every name vacuously."""
    shape = _shape()
    for good in ("instagram_read", "instagram_search", "x_fetch", "room_list", "transcript_read"):
        assert shape.match(good), good
    for bad in ("read_instagram", "instagram", "instagramread", "instagram_get",
                "my_rooms", "read_room"):
        assert not shape.match(bad), bad


# Session control and pace are not Notebook kinds. note_merge is explicitly
# retained by 29 section 4 pending its own routing measurement.
def test_wake_pass_verbs_use_domain_then_verb():
    from nora.memory.adapters.tools.wake import WAKE_VERB_NAMES

    assert set(WAKE_VERB_NAMES) == {"graph_propose", "graph_commit"}
    assert all(_CHARSET.fullmatch(name) and _shape().fullmatch(name) for name in WAKE_VERB_NAMES)


def test_arm_b_has_only_the_unified_send_tool():
    assert "message_send" in NATIVE_TOOLS
    retired = {"reply_send", "room_send", "media_send", "reaction_send"}
    assert retired.isdisjoint(NATIVE_TOOLS)


def test_graph_and_observation_reads_own_the_retired_tool_capabilities():
    assert {"graph_search", "graph_read", "observation_query", "poll_read"} <= NATIVE_TOOLS.keys()
    retired_room_tool = "_".join(("room", "read"))
    assert {retired_room_tool, "rollup_read", "record_query", "room_state_read"}.isdisjoint(
        NATIVE_TOOLS
    )


def test_retired_source_reads_have_no_runtime_tool_wiring():
    from importlib.util import find_spec
    from inspect import signature

    from nora.agent.registry import ToolRegistry

    assert {"rollup", "record"}.isdisjoint(signature(ToolRegistry).parameters)
    for module in ("nora.agent.rollup_read", "nora.infra.sql.rollup_read",
                   "nora.infra.sql.record_query"):
        assert find_spec(module) is None
