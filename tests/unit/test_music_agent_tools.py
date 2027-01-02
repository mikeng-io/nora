"""The music tools: which player the chat gives them, the wiring-gap and no-tagger refusals, and
the delegation to that player. The players themselves have tests of their own."""

from __future__ import annotations

from unittest.mock import AsyncMock

from nora.agent.room import Room
from nora.agent.surface import ToolScope
from nora.agent.tool_deps import (
    ConversationDeps,
    RuntimeDeps,
    ToolCollaborators,
    ToolDeps,
    TurnDeps,
)
from nora.agent.tools import build_tool_specs
from nora.domain.models import PersonRef
from nora.domain.ports import MusicAsker, MusicBridges, MusicToolOutcome
from nora.obs.metrics import Metrics
from tests.builders import HONG_KONG


class _FakePersons:
    """`platform_ids` is the only method the music tools call."""

    def __init__(self, ids: frozenset[str] = frozenset()) -> None:
        self._ids = ids

    def platform_ids(self, platform: str, person_id: str) -> frozenset[str]:
        return self._ids if platform == "discord" else frozenset()


class _FakeBridge:
    def __init__(self, *, play_outcome=None, skip_outcome=None, top_outcome=None,
                 stop_outcome=None, status_outcome=None, volume_outcome=None) -> None:
        self.play_outcome = play_outcome
        self.skip_outcome = skip_outcome
        self.top_outcome = top_outcome
        self.stop_outcome = stop_outcome
        self.status_outcome = status_outcome
        self.volume_outcome = volume_outcome
        self.play_calls: list[dict] = []
        self.top_calls: list[dict] = []

    async def play(self, *, conversation_id, sender_ids, query_or_url):
        self.play_calls.append(
            {"conversation_id": conversation_id, "sender_ids": sender_ids,
             "query_or_url": query_or_url},
        )
        return self.play_outcome

    async def skip(self, *, conversation_id):
        return self.skip_outcome

    async def top(self, *, conversation_id, position):
        self.top_calls.append({"conversation_id": conversation_id, "position": position})
        return self.top_outcome

    async def stop(self, *, conversation_id):
        return self.stop_outcome

    async def status(self, *, conversation_id):
        return self.status_outcome

    async def set_volume(self, *, conversation_id, percent):
        return self.volume_outcome


class _FakeGroup:
    """Answers every call `ok` and keeps what it was asked."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def __getattr__(self, name: str):
        async def _call(**asked) -> MusicToolOutcome:
            self.calls.append((name, asked))
            return MusicToolOutcome(status="ok", title="APT.", note="Said.", upcoming=("B", "C"))
        return _call


_MILES = PersonRef(person_id="miles", name="Miles")


def _specs(*, platform: str, persons=None, music=None, group=None, tagger=None,
           unit: str | None = "family", chat: str = "group") -> dict:
    room = Room(
        platform=platform, conversation_id="g1/c1", roster_source=None,
        persons=persons or _FakePersons(), tagger=tagger,
    )
    specs = build_tool_specs(
                deps=ToolDeps(
                    zone=HONG_KONG,
                    turn=TurnDeps(
                        store=None,
                        conversation_id="g1/c1",
                        conversation_type=chat,
                        persons=persons or _FakePersons(),
                        deliverer=None,
                        metrics=Metrics(),
                        room=room,
                    ),
                    collaborators=ToolCollaborators(
                        conversation=ConversationDeps(music=MusicBridges(voice=music, group=group)),
                        runtime=RuntimeDeps(unit_for=lambda *_: unit),
                    ),
                ),
            )
    return {s.name: s.call for s in specs}


_VERBS = ("music_play", "music_cancel", "music_update", "music_read")


async def test_the_chat_decides_which_player_a_music_tool_controls():
    asked = (
        ("music_play", {"query": "apt"}, "play", {"query_or_url": "apt"}),
        ("music_read", {}, "status", {}),
        ("music_cancel", {"scope": "track"}, "skip", {}),
        ("music_cancel", {"scope": "queue"}, "stop", {}),
        ("music_update", {"position": 2}, "top", {"position": 2}),
        ("music_update", {"paused": True}, "stop", {}),
        ("music_update", {"paused": False}, "resume", {}),
    )
    for platform in ("signal", "whatsapp", "telegram", "portal"):
        voice, group = _FakeGroup(), _FakeGroup()
        tools = _specs(platform=platform, music=voice, group=group, tagger=_MILES)
        asker = MusicAsker(person_id="miles", platform=platform, conversation_id="g1/c1",
                           unit="family", opens=AsyncMock())
        for tool, args, called, given in asked:
            out = await tools[tool](**args)
            assert group.calls.pop() == (called, {"asker": asker, **given}), tool
            assert out == {"status": "ok", "title": "APT.", "next": ["B", "C"], "note": "Said."}
        assert voice.calls == []

    voice, group = _FakeGroup(), _FakeGroup()
    tools = _specs(platform="discord", music=voice, group=group, tagger=_MILES,
                   persons=_FakePersons(frozenset({"9999"})))
    for tool, args, called, given in asked:
        out = await tools[tool](**args)
        if "paused" in args:
            assert out["status"] == "unavailable" and "/music pause" in out["note"]
            continue
        accounts = {"sender_ids": frozenset({"9999"})} if tool == "music_play" else {}
        assert voice.calls.pop() == (called, {"conversation_id": "g1/c1", **given, **accounts})
    assert group.calls == []


async def test_a_chats_music_is_never_changed_for_somebody_unnamed_or_by_guessing_its_unit():
    group = _FakeGroup()
    tools = _specs(platform="signal", group=group, tagger=None)
    for tool, args in (("music_play", {"query": "apt"}), ("music_read", {}),
                       ("music_cancel", {"scope": "track"}), ("music_update", {"position": 1})):
        assert (await tools[tool](**args))["status"] == "unavailable", tool
    assert group.calls == []
    for elsewhere in ({"unit": None}, {"chat": "dm"}):
        await _specs(platform="signal", group=group, tagger=_MILES, **elsewhere)["music_read"]()
        assert group.calls.pop()[1]["asker"].unit is None, elsewhere


async def test_the_group_players_volume_is_the_devices_own():
    group = _FakeGroup()
    out = await _specs(platform="signal", group=group, tagger=_MILES)["music_update"](volume=50)
    assert (out["status"], group.calls) == ("unavailable", [])
    assert "device" in out["note"]


async def test_one_change_at_a_time_is_asked_of_a_player():
    group = _FakeGroup()
    tools = _specs(platform="signal", group=group, tagger=_MILES)
    for args in ({}, {"position": 1, "paused": True}):
        assert (await tools["music_update"](**args))["status"] == "unavailable"
    assert group.calls == []


def test_a_group_list_is_offered_only_where_it_is_served_and_only_when_a_person_asks():
    for verb in _VERBS:
        assert ToolScope(platform="discord").admits(verb)
        assert not ToolScope(platform="signal").admits(verb)
        assert ToolScope(platform="signal", group_music=True).admits(verb)
        for pass_ in ({"tag_turn": False}, {"tag_turn": False, "engagement": True},
                      {"tag_turn": False, "dreamer": True}, {"tag_turn": False, "worker": True}):
            scope = ToolScope(platform="signal", group_music=True, **pass_)
            assert not scope.admits(verb), (verb, pass_)


async def test_music_play_is_unavailable_with_no_bridge_wired():
    tools = _specs(platform="discord", music=None)
    out = await tools["music_play"](query="apt")
    assert out["status"] == "unavailable"


async def test_music_play_is_unavailable_with_no_tagger():
    bridge = _FakeBridge()
    tools = _specs(platform="discord", music=bridge, tagger=None)
    out = await tools["music_play"](query="apt")
    assert (out["status"], bridge.play_calls) == ("unavailable", [])


async def test_music_play_is_unavailable_when_tagger_has_no_discord_id():
    tools = _specs(
        platform="discord", music=_FakeBridge(), tagger=_MILES,
        persons=_FakePersons(frozenset()),
    )
    out = await tools["music_play"](query="apt")
    assert out["status"] == "unavailable"


async def test_music_play_passes_the_taggers_discord_id_and_the_query():
    bridge = _FakeBridge(
        play_outcome=MusicToolOutcome(status="ok", title="APT.", url="https://y/1"),
    )
    tools = _specs(
        platform="discord", music=bridge, tagger=_MILES,
        persons=_FakePersons(frozenset({"9999"})),
    )
    out = await tools["music_play"](query="apt")
    assert out == {
        "status": "ok", "title": "APT.", "url": "https://y/1",
        "note": "Started playing now. Your reply is the only announcement the "
                "channel gets, so name the track.",
    }
    assert bridge.play_calls == [
        {"conversation_id": "g1/c1", "sender_ids": frozenset({"9999"}), "query_or_url": "apt"},
    ]


async def test_music_play_passes_every_discord_id_the_person_has_not_just_one():
    """A person mapped to TWO Discord accounts in identity.toml: picking an
    arbitrary one of the two here (rather than handing the bridge the full set)
    would leave them in a voice channel on one account while the tool checked
    the other, and refuse them although they are already in the channel -- only
    `MusicToolBridge`, which can see who is actually in a voice channel right
    now, is in a position to pick the right one."""
    bridge = _FakeBridge(
        play_outcome=MusicToolOutcome(status="ok", title="APT.", url="https://y/1"),
    )
    tools = _specs(
        platform="discord", music=bridge, tagger=_MILES,
        persons=_FakePersons(frozenset({"9999", "8888"})),
    )

    await tools["music_play"](query="apt")

    [call] = bridge.play_calls
    assert call["sender_ids"] == frozenset({"9999", "8888"})


async def test_music_cancel_reports_nothing_found():
    bridge = _FakeBridge(skip_outcome=MusicToolOutcome(status="nothing_found"))
    tools = _specs(platform="discord", music=bridge)
    out = await tools["music_cancel"](scope="track")
    assert out == {"status": "nothing_found", "note": "Say so plainly, and don't guess."}


async def test_music_update_is_absent_off_discord():
    assert not ToolScope(platform="signal").admits("music_update")


async def test_music_update_reports_nothing_found():
    bridge = _FakeBridge(top_outcome=MusicToolOutcome(status="nothing_found"))
    tools = _specs(platform="discord", music=bridge)
    out = await tools["music_update"](position=5)
    assert out == {"status": "nothing_found", "note": "Say so plainly, and don't guess."}


async def test_music_update_passes_the_position_and_reports_the_moved_track():
    bridge = _FakeBridge(top_outcome=MusicToolOutcome(status="ok", title="Track C"))
    tools = _specs(platform="discord", music=bridge)

    out = await tools["music_update"](position=3)

    assert out == {"status": "ok", "title": "Track C"}
    [call] = bridge.top_calls
    assert call["position"] == 3


async def test_music_cancel_reports_ok():
    bridge = _FakeBridge(stop_outcome=MusicToolOutcome(status="ok"))
    tools = _specs(platform="discord", music=bridge)
    out = await tools["music_cancel"](scope="queue")
    assert out == {"status": "ok"}


async def test_music_read_reports_now_playing():
    bridge = _FakeBridge(
        status_outcome=MusicToolOutcome(status="ok", title="APT.", url="https://y/1"),
    )
    tools = _specs(platform="discord", music=bridge)
    out = await tools["music_read"]()
    assert out == {"status": "ok", "title": "APT.", "url": "https://y/1"}


async def test_music_update_reports_applied():
    bridge = _FakeBridge(
        volume_outcome=MusicToolOutcome(status="ok", note="Volume set to 50%."),
    )
    tools = _specs(platform="discord", music=bridge)
    out = await tools["music_update"](volume=50)
    assert out == {"status": "ok", "note": "Volume set to 50%."}


async def test_music_update_nothing_playing():
    bridge = _FakeBridge(volume_outcome=MusicToolOutcome(status="nothing_found"))
    tools = _specs(platform="discord", music=bridge)
    out = await tools["music_update"](volume=200)
    assert out["status"] == "nothing_found"


async def test_music_update_unavailable_with_no_bridge():
    tools = _specs(platform="discord", music=None)
    out = await tools["music_update"](volume=80)
    assert out["status"] == "unavailable"


# ---- ADR 0015 §3: how to report a status rides in the result ----


_OPERATIONS = (
    ("music_play", {"query": "apt"}, "play_outcome"),
    ("music_cancel", {"scope": "track"}, "skip_outcome"),
    ("music_update", {"position": 2}, "top_outcome"),
    ("music_cancel", {"scope": "queue"}, "stop_outcome"),
    ("music_read", {}, "status_outcome"),
    ("music_update", {"volume": 50}, "volume_outcome"),
)


async def test_every_non_ok_music_read_carries_a_note():
    """ADR 0015 §3/§6: each description only NAMES `nothing_found` and
    `unavailable`; how to report them is the result's `note`. Driven for every
    verb, with the bridge's own note and without one (a bridge that set none
    must still hand the model a reporting clause), plus the tool-side refusals."""
    tagged = {"tagger": _MILES, "persons": _FakePersons(frozenset({"9999"}))}
    cases = []
    for verb, args, field in _OPERATIONS:
        for outcome in (
            MusicToolOutcome(status="nothing_found"),
            MusicToolOutcome(status="nothing_found", note="Nothing is playing."),
            MusicToolOutcome(status="unavailable"),
            MusicToolOutcome(status="unavailable", note="Discord isn't connected right now."),
        ):
            tools = _specs(platform="discord", music=_FakeBridge(**{field: outcome}), **tagged)
            cases.append((f"{verb}/{outcome.status}/{outcome.note!r}", outcome.status,
                          await tools[verb](**args)))
        cases.append((f"{verb}/off", "unavailable",
                      await _specs(platform="discord", music=None, **tagged)[verb](**args)))
        cases.append(
            (
                f"{verb}/bridge_none",
                "unavailable",
                await _specs(platform="discord", music=_FakeBridge(), **tagged)[verb](**args),
            )
        )
    cases.append(("music_play/no_tagger", "unavailable",
                  await _specs(platform="discord", music=_FakeBridge())["music_play"](
                      query="apt")))
    cases.append(("music_update/range", "unavailable",
                  await _specs(platform="discord", music=_FakeBridge())["music_update"](
                      volume=500)))
    for case, status, out in cases:
        assert out["status"] == status, (case, out)
        assert isinstance(out.get("note"), str) and out["note"].strip(), case
        assert "\u2014" not in out["note"] and "\u2013" not in out["note"], case
    # The bridge's own words are kept, not replaced.
    with_bridge_note = next(o for c, _, o in cases if c.startswith("music_cancel/nothing_found/'N"))
    assert with_bridge_note["note"].startswith("Nothing is playing.")


async def test_music_play_ok_note_follows_queued():
    """The two ok-reporting rules not in music_play's description arrive
    only with the outcome they are about: «queued» when it went behind
    something, the only-announcement rule when it actually started."""
    def _tools(queued: bool) -> dict:
        outcome = MusicToolOutcome(status="ok", title="APT.", queued=queued)
        return _specs(platform="discord", music=_FakeBridge(play_outcome=outcome),
                      tagger=_MILES, persons=_FakePersons(frozenset({"9999"})))

    queued = await _tools(True)["music_play"](query="apt")
    assert queued["queued"] is True
    assert "queued" in queued["note"]
    assert "only announcement" not in queued["note"]

    started = await _tools(False)["music_play"](query="apt")
    assert "queued" not in started
    assert "only announcement" in started["note"]
    assert "queued" not in started["note"]


async def test_music_ok_carries_no_reporting_note_except_play():
    """`ok` from the other verbs is the bridge's data only; music_update's
    `note` is the bridge's «Volume set to N%.», never overloaded."""
    ok = MusicToolOutcome(status="ok", title="T")
    tools = _specs(platform="discord", music=_FakeBridge(
        skip_outcome=ok, top_outcome=ok, stop_outcome=ok, status_outcome=ok,
        volume_outcome=MusicToolOutcome(status="ok", note="Volume set to 50%."),
    ))
    for verb, args, field in _OPERATIONS:
        if field not in {"play_outcome", "volume_outcome"}:
            assert "note" not in await tools[verb](**args), verb
    assert (await tools["music_update"](volume=50))["note"] == "Volume set to 50%."
