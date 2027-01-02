"""`ToolRegistry` — the DEC-10 source of native-tool budgets and the
one place that builds them for a tag, adapted to Strands tool objects."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from nora.agent.catalog.groups import (
    COMPUTER_TOOLS,
    NATIVE_TOOL_BUDGETS,
)
from nora.agent.guards import Deliverer
from nora.agent.mcp import McpToolGroup
from nora.agent.registry import ToolRegistry
from nora.agent.room import Room
from nora.agent.tool_deps import (
    ComputerDeps,
    ConversationDeps,
    ToolCollaborators,
)
from nora.doctrine.loader import Doctrine
from nora.domain.models import ConversationTarget
from nora.obs.metrics import Metrics
from nora.testing import FakeBrowserRunner, FakeComputerSessionStore, FakeSandboxRuntime
from tests.builders import HONG_KONG
from tests.fakes import SinkSender

ROOT = Path(__file__).resolve().parents[2]
TARGET = ConversationTarget("signal", "g1", "group")


def _doctrine() -> Doctrine:
    return Doctrine(
        sections=(), text="<nora_doctrine>be helpful</nora_doctrine>", doctrine_text="be helpful",
        sha256="deadbeef", runtime_context="", loaded_at=0.0,
    )


class _FakeStore:
    async def recent(self, *, conversation_id: str, limit: int):
        return []


class _FakePersons:
    def resolve(self, platform: str, sender_id: str):
        return None


def _deliverer() -> Deliverer:
    return Deliverer(
        store=_FakeStore(), adapter=SinkSender(), target=TARGET, doctrine=_doctrine(),
        canary="C", tag_id="t1", nora_sender_id="nora",
        message_cap=NATIVE_TOOL_BUDGETS["message_send"], audience="tag", metrics=Metrics(),
    )


def _room() -> Room:
    return Room(
        # Discord — the music verbs ride on this platform's catalog, so the
        # full-table registry contracts below see all six of them. A
        # non-Discord room's catalog deliberately omits them (a
        # catalog-level platform filter); that cut is pinned by
        # `test_non_discord_catalog_omits_music_tools`.
        platform="discord", conversation_id="g1", roster_source=None,
        persons=_FakePersons(),
    )


_GRAPH_PROFILES = object()
_SOCIAL_ITEMS = object()
_DOCUMENTS = object()


def test_the_document_tools_are_offered_only_when_documents_are_wired():
    """`[documents] enabled = false` (the shipped default) builds the registry with
    no document service, and then no turn carries either tool:
    the portal pages that open a document ship later. Wired, both are offered."""
    names = {"document_publish", "document_read", "document_set_status"}
    off = ToolRegistry(zone=HONG_KONG)
    assert names.isdisjoint({t.tool_name for t in _built_tools(off, dream_adaptor="")})
    on = ToolRegistry(
            zone=HONG_KONG,
            collaborators=ToolCollaborators(conversation=ConversationDeps(documents=_DOCUMENTS)),
        )
    assert names <= {t.tool_name for t in _built_tools(on, dream_adaptor="")}


def _surface(registry: ToolRegistry, *, defer: bool):
    return registry.surface(
        store=_FakeStore(), conversation_id="g1", conversation_type="group",
        persons=_FakePersons(), deliverer=_deliverer(),
        metrics=Metrics(), room=_room(), defer=defer,
    )


@pytest.mark.parametrize("defer", [False, True])
def test_the_computer_tools_are_offered_only_when_a_computer_is_wired(defer):
    """`[computer] enabled = false` (the shipped default) wires no runtime, so no turn carries a
    computer tool. Fully wired, `COMPUTER_TOOLS` are offered (deferred: shelf and catalogue);
    without a browser manager the browser verbs are withheld."""

    def catalogued(surface) -> set[str]:
        # `- name — ...` for a shelved tool, `* name — ...` for a resident one.
        return {
            m.group(1)
            for line in surface.catalogue.splitlines()
            if (m := re.match(r"[-*] (\w+) ", line))
        }

    off = _surface(ToolRegistry(zone=HONG_KONG), defer=defer)
    assert COMPUTER_TOOLS.isdisjoint(off.admitted | catalogued(off))
    assert COMPUTER_TOOLS.isdisjoint(set(off.shelf.names()))
    # A shared VM (`[computer]` on, `[computer.scoped]` off) has no queue and
    # no browser manager, so `web_browse`, `computer_capture` and
    # `computer_cancel` would only answer `unavailable` and stay withheld.
    no_browser = _surface(
        ToolRegistry(
            zone=HONG_KONG,
            collaborators=ToolCollaborators(
                computer=ComputerDeps(
                    computer=FakeSandboxRuntime(), computer_sessions=FakeComputerSessionStore()
                ),
            ),
        ),
        defer=defer,
    )
    assert no_browser.admitted >= COMPUTER_TOOLS - {
        "web_browse",
        "computer_capture",
        "computer_cancel",
    }
    assert {"web_browse", "computer_capture", "computer_cancel"}.isdisjoint(
        no_browser.admitted | catalogued(no_browser)
    )
    # Scoped wiring (`[computer.scoped]`): the admission queue and the
    # browser manager are real, so capture and cancel are offered;
    # `web_browse` still waits on a BrowserRunner.
    scoped_registry = ToolRegistry(
        zone=HONG_KONG,
        collaborators=ToolCollaborators(
            computer=ComputerDeps(
                computer=FakeSandboxRuntime(),
                browser=FakeBrowserRunner(),
                computer_admission=object(),
                browser_manager=object(),
                computer_sessions=FakeComputerSessionStore(),
            ),
        ),
    )
    on = _surface(scoped_registry, defer=defer)
    assert on.admitted >= COMPUTER_TOOLS
    assert catalogued(on) >= COMPUTER_TOOLS
    if defer:
        assert set(on.shelf.names()) >= COMPUTER_TOOLS


def _built_tools(registry: ToolRegistry, *, dream_adaptor: str = "proactive") -> list:
    """The DECLARED surface; the default `dream_adaptor` is a name, so Dreamer-only tools count."""
    return registry.build(
        store=_FakeStore(), conversation_id="g1", conversation_type="group",
        persons=_FakePersons(), deliverer=_deliverer(),
        metrics=Metrics(), room=_room(), dream_adaptor=dream_adaptor,
    )


# ---- time-shiftability (DEC-40) ------------------------------

# ---- the plugin-provided activation tool (DEC-50, activating DEC-48) ----------


# ---- discovered MCP tools ----------------------------------------------------

class _FakeMcpTool:
    def __init__(self, tool_name: str) -> None:
        self.tool_name = tool_name


def _mcp_groups() -> dict[str, McpToolGroup]:
    return {
        "demo": McpToolGroup(
            budget=5,
            tools=(_FakeMcpTool("demo_server_status"), _FakeMcpTool("demo_weekly")),
        ),
    }


class _SpyMcpTool:
    """A discovered tool that records each call it actually runs."""

    def __init__(self, tool_name: str, ran: list[str]) -> None:
        self.tool_name = tool_name
        self.tool_type = "mcp"
        self._ran = ran

    async def stream(self, tool_use: dict, invocation_state: dict, **kwargs: Any):
        self._ran.append(tool_use["toolUseId"])
        yield {"ok": self.tool_name}


class _BudgetTestEnvelope:
    def stream(self, _act, call, _judge, _duplicate):
        return call()


# ---- [llm.budgets]: a per-deployment DELTA, not a second table -------------


# ---- read/act: the Dreamer's ceiling ----------------------------------------


# Hand-listed HERE, in the test, and DERIVED in the code: a hand-copied list of
# act verbs goes stale as verbs are added (the events family, DEC-117), and a
# stale list would hand a background agent write verbs.
ACT_VERBS = frozenset({"document_revise", "graph_commit",
    # a command, a file write and a file edit all
    # change the room's workspace.
    "computer_run", "computer_write", "computer_edit",
    # the browser clicks, types and scrolls in a page.
    "web_browse",
    # S3a: an export publishes (a Drop link, an attachment) or stores, and an
    # import writes into the workspace.
    "computer_export", "computer_import",
    # a capture writes a new file into the room's workspace, and a cancel
    # moves a task row and stops real guest work.
    "computer_capture", "computer_cancel",
    # commits a document other people can open.
    "document_publish",
    # Appends a `document_state` row: archives, deletes or restores a document.
    "document_set_status",
    # starting a worker and ending one are acts (a worker runs, a row is
    # written); the list and the read are reads.
    "subagent_create", "subagent_cancel",
    # the worker's checkpoint replaces a row's value, an act.
    "checkpoint_update",
    "message_send", "poll_create", "poll_vote",
    # store words to approve, and a choice to answer, in the portal.
    "draft_create", "offer_create",
    # DEC-137: generation is an external side effect (provider call +
    # artifact hosting), never a read — the Dreamer may not generate.
    "image_create",
    # starts a clip on a provider and writes a job row.
    "video_create",
    # `graph_dispute` (the graph surface's dispute door, 35 §2) writes and
    # can hide a line at once: an act for the same reason.
    "member_update", "graph_dispute",
    # erases what was learned of the sender's face.
    "recognition_cancel",
    # Discord-only music — every verb
    # but `music_read` mutates the voice session or its queue.
    "music_play", "music_cancel", "music_update", "social_engage", "social_relation",
})

# The full read-only set as declared today. Pinned so that ADDING a tool is a
# decision rather than an omission: a new read tool that forgets the flag turns
# this red as MISSING, and a new act verb that wrongly carries it turns the
# test above red as a LEAK. The two directions are what make a fail-closed
# default safe.
READ_ONLY = frozenset({"document_list",
    # registers shelf tools onto this turn's own
    # agent and nothing else — no store, no room, nothing outside the turn.
    "tool_load",
    "clock_read", "math_run", "route_search", "location_read", "place_read",
    # `location_query` reads only the derived store (SELECT-only): a read everywhere,
    # Dreamer-ELIGIBLE but not granted; `place_read` above resolves coordinates without writing. A
    # read verb missing the flag turns the classification test red by name.
    "location_query",
    # `routine_read` reads the same substrate through the same
    # guard; a read everywhere, room-roster-scoped, not granted to a Dreamer.
    "routine_read",
    # `activity_read` is a pure read at every layer (one batched Steam call and the Discord
    # gateway's voice cache, no writes). Dreamer-ELIGIBLE (the proactive decide turn holds it) but
    # NOT in `UNIT_SAFE_TOOLS`: it is room-roster-scoped, same as location_query.
    "activity_read", "activity_query",
    # the room tools read policy, health, rosters
    # and stored messages, and write nothing.
    "room_list", "transcript_read",
    # a Record read under lineage.
    "poll_list", "poll_read", "observation_query",
    "place_list", "transcript_search", "member_list", "member_search",
    "media_fetch",
    # DEC-316: the graph surface's memory search, an index read
    "graph_search", "graph_read",
    # reads a shared file; the account cannot write.
    "file_fetch", "media_search",
    "web_search", "web_fetch",
    "version_list", "version_read", "gif_search",

    "social_read",
    "music_read",
    # , the live social cutover: the X tools are pure reads at all three layers, the
    # tools' closed vocabulary, the bridge's host-side allowlist, this
    # declaration.
    "social_fetch", "social_search",
    # reads a file in the room's own workspace and
    # writes nothing there (its audit row is a log of the call, like
    # `_log_call`, not an effect of it). Eligible, not granted.
    "computer_read",
    # reads Nora's own session rows and the
    # room's observed state; writes nothing.
    "computer_session_list",
    # reads one document of the room; writes nothing.
    "document_read",
    # this room's background jobs; a read of the outbox row and the
    # worker's in-memory progress. Eligible, never granted (tag-only by `ToolScope`).
    "subagent_list", "subagent_read",
})
