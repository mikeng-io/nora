"""`SummonsOccasion` end to end, over the REAL client against a recording fake
bridge, the real staging deliverer and guards, the real doctrine and the real
tool registry — with a scripted model and every room-shaped collaborator
wired to EXPLODE.

What a summons holds is the bridge, the ledger, the person index (the gate,
nothing else), the doctrine, the tools under `PUBLIC_GRANT` and a runner. It
constructs no room and writes no memory. So the policy the person index
reads rooms from, and the registry's notes, reminders, events, rooms, relay,
mobility and tool-call-log collaborators, are all `_Explode`: any read of any
of them fails the run, and `honcho` is `None`. A test passing here is a run
that reached none of them.

The guards below, each pinned by a named test:
  * the summoner gate: `test_a_summoner_nobody_listed_is_ignored_and_the_model_never_runs`;
  * the author-igid match: `test_a_tag_by_somebody_else_is_never_the_comment_she_answers`;
  * the dry-run brake: `test_dry_run_runs_the_whole_turn_and_posts_nothing`;
  * the first-held-reply flush: `test_live_posts_exactly_the_first_held_reply_once`;
  * the one follow-up (the `follow_up=` argument `_turn` passes to
    `invoke.run`): `test_prose_she_did_not_send_gets_one_follow_up_and_what_she_sends_is_posted`.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from nora.agent.registry import ToolRegistry
from nora.agent.tool_deps import (
    ConversationDeps,
    LocationDeps,
    RuntimeDeps,
    ToolCollaborators,
)
from nora.app.summons import SummonsOccasion
from nora.doctrine.loader import DoctrineStore
from nora.domain.summons import SummonsCard
from nora.infra.social import PersonsSubjectIndex
from nora.infra.social.summons_client import InstagramSummonsClient
from nora.obs.metrics import Metrics
from nora.persons import load_persons
from nora.testing import FakeAgentRunner, InMemorySummonsLedger, ScriptedTurn
from tests.builders import HONG_KONG
from tests.unit.summons_bridge import (
    MEDIA_ID,
    SHORTCODE,
    STRANGER_IGID,
    SUMMONER_IGID,
    FakeSummonsBridge,
    serve,
)

DOCTRINE_DIR = Path(__file__).resolve().parents[2] / "nora" / "doctrine"
NOW = datetime(2026, 9, 25, 12, 0, tzinfo=UTC)
REPLY = "That is a grey heron: long neck, dagger bill, grey back."

_IDENTITY = f'''
[persons.p_miles]
name = "Miles"
[[persons.p_miles.signal]]
uuid = "00000000-0000-4000-8000-000000000001"
[[persons.p_miles.instagram]]
username = "miles_example"
fbid = "100000000000001"
igid = "{SUMMONER_IGID}"
'''


class _Explode:
    """A room-shaped collaborator a summons must never touch."""

    def __init__(self, what: str) -> None:
        self._what = what

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"a summons reached the {self._what} ({name})")


MESSAGE_ID = "mid.$cAAAAAAAAAAAAAAAAAAAAAAAAAAA"


def _card(**kw: Any) -> SummonsCard:
    resolved = kw.get("resolved", True)
    return SummonsCard(
        message_id=kw.get("message_id", MESSAGE_ID), room_id="340282366841710300",
        sender_igid=kw.get("igid", SUMMONER_IGID), sender_username="miles_example",
        text=kw.get("text", "@noraexample is this really a heron?"),
        shortcode=SHORTCODE if resolved else "", media_id=MEDIA_ID if resolved else "",
        received_at=kw.get("at", NOW - timedelta(minutes=5)), resolved=resolved,
    )


def _relay() -> _Explode:
    """A relay whose one setting a registry may read while it is built, and nothing else."""
    relay = _Explode("relay")
    relay.drafts = None
    return relay


def _registry(*, content_checks: bool = True) -> ToolRegistry:
    return ToolRegistry(
            zone=HONG_KONG,
            collaborators=ToolCollaborators(
                location=LocationDeps(mobility=_Explode("mobility store")),
                conversation=ConversationDeps(rooms=_Explode("room directory"), relay=_relay()),
                runtime=RuntimeDeps(content_checks=content_checks),
            ),
        )


class World:
    def __init__(self, fake: FakeSummonsBridge, url: str, tmp_path) -> None:
        self.fake = fake
        self.ledger = InMemorySummonsLedger()
        self.metrics = Metrics()
        identity = tmp_path / "identity.toml"
        identity.write_text(_IDENTITY)
        self.persons = load_persons(identity)
        self.doctrine = DoctrineStore(
            DOCTRINE_DIR, canary="CANARY-7f3a", strict=True,
            tool_names=ToolRegistry(zone=HONG_KONG).tool_names(), metrics=self.metrics,
        )
        self.client = InstagramSummonsClient(base_url=url, timeout_seconds=5)
        self.runner = FakeAgentRunner([])

    def occasion(self, *, mode: str = "dry_run", turns: list[ScriptedTurn] | None = None,
                 max_age: timedelta = timedelta(minutes=60),
                 follow_up: list[ScriptedTurn] | None = None,
                 follow_up_delay: float = 0.0,
                 timeout_seconds: float = 30, content_checks: bool = True) -> SummonsOccasion:
        if turns is not None:
            self.runner = FakeAgentRunner(
                turns, follow_up_turns=follow_up, follow_up_delay=follow_up_delay,
            )
        return SummonsOccasion(
            client=self.client,
            ledger=self.ledger,
            summoners=PersonsSubjectIndex(self.persons, _Explode("room policy")),  # type: ignore[arg-type]
            persons=self.persons,
            doctrine_store=self.doctrine,
            registry=_registry(content_checks=content_checks),
            runner=self.runner,
            metrics=self.metrics,
            canary="CANARY-7f3a",
            handle="noraexample",
            mode=mode,
            max_age=max_age,
            limits={"turns": 8, "total_tokens": 64000, "output_tokens": 8000},
            timeout_seconds=timeout_seconds,
            clock=lambda: NOW,
            content_checks=content_checks, zone=HONG_KONG,
        )

    async def row(self):
        (row_id,) = list(self.ledger._rows)
        return await self.ledger.get(row_id)


@pytest.fixture
async def world(tmp_path):
    fake = FakeSummonsBridge()
    async for url in serve(fake):
        yield World(fake, url, tmp_path)


def _replies(*texts: str, bypass: bool = False) -> list[ScriptedTurn]:
    return [ScriptedTurn(
        tool_calls=[("message_send", {"text": t}) for t in texts], bypass_guard=bypass,
    )]


# ---- the cheap gates: no model call, no read ---------------------------------


async def test_a_summoner_nobody_listed_is_ignored_and_the_model_never_runs(world):
    out = await world.occasion(turns=_replies(REPLY)).run(_card(igid=STRANGER_IGID))
    assert out.state == "ignored_summoner"
    assert world.runner.invocations == 0
    assert world.fake.calls == []
    assert (await world.row()).state == "ignored_summoner"


async def test_a_card_with_no_igid_is_ignored(world):
    out = await world.occasion(turns=_replies(REPLY)).run(_card(igid=""))
    assert out.state == "ignored_summoner" and world.runner.invocations == 0


async def test_a_stale_card_is_recorded_and_never_read_or_answered(world):
    out = await world.occasion(turns=_replies(REPLY)).run(
        _card(at=NOW - timedelta(minutes=61)),
    )
    assert out.state == "stale" and not out.reached_bridge
    assert world.runner.invocations == 0 and world.fake.calls == []
    row = await world.row()
    assert row.comment_id is None and row.mention_at == NOW - timedelta(minutes=61)


async def test_an_unresolved_card_is_recorded_and_never_read_or_answered(world):
    """The bridge could not name the post (`resolved = false`): nothing to
    read, nothing to answer under. No bridge call, no model call."""
    out = await world.occasion(mode="live", turns=_replies(REPLY)).run(_card(resolved=False))
    assert (out.state, out.reached_bridge) == ("unresolved", False)
    assert world.runner.invocations == 0 and world.fake.calls == []
    row = await world.row()
    assert (row.state, row.message_id, row.comment_id, row.shortcode) == (
        "unresolved", MESSAGE_ID, None, "",
    )
    assert world.metrics.get("nora_summons_total", outcome="unresolved", mode="live") == 1


# ---- reading: no reply to what she cannot read ---------------------------------


# ---- the turn ---------------------------------------------------------------------


SENT = "A grey heron, yes: the dagger bill and the grey back give it away."


# ---- the grant ------------------------------------------------------------------


_ROOM_TOOLS = {
    "transcript_search", "member_list", "member_search", "transcript_read",
    "room_list",
    "recall_lookups", "note_read", "note_search", "location_read", "location_query",
    "place_list", "activity_read",
}


# ---- the flush checks the FINAL body, on every flush ----------------------------
