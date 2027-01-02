"""Check that live social result notes contain no em or en dash."""

from __future__ import annotations

import ast
import inspect
import re
import textwrap
import typing

import pytest

from nora.agent.link_owners import (
    _INSTAGRAM_MOBILE_PAGE_LINK,
    _INSTAGRAM_PAGE_LINK,
    _WEB_FETCH_INSTAGRAM_MOBILE_PAGE,
    _WEB_FETCH_INSTAGRAM_PAGE,
)
from nora.agent.registry import ToolRegistry
from nora.agent.room import Room
from nora.agent.toolkit.pages import _URL_AND_LINK_DIFFER
from nora.infra.social import instagram_client, render, results
from nora.obs.metrics import Metrics
from nora.social.adapters.tools.shared import (
    _INSTAGRAM_FAILED,
    _INSTAGRAM_OFF,
    _LINKEDIN_FAILED,
    _LINKEDIN_OFF,
    _LINKEDIN_READ_NOTES,
    _LINKEDIN_SEARCH_NOTES,
    _LINKEDIN_UNASKED,
    _X_NOTES,
    _X_OFF,
)
from tests.builders import HONG_KONG
from tests.fakes import SinkSender

_DASH = re.compile("[–—]")
_TOOLS = ("social_fetch", "social_search")


class _NoStore:
    async def recent(self, *, conversation_id: str, limit: int):
        return []


class _NoPersons:
    by_person: typing.ClassVar[dict] = {}

    def resolve(self, platform, sender_id):
        return None


def _calls() -> dict:
    room = Room(platform="signal", conversation_id="g1", roster_source=None, persons=_NoPersons())
    specs = ToolRegistry(zone=HONG_KONG).specs(
        store=_NoStore(), conversation_id="g1", conversation_type="group",
        persons=_NoPersons(), deliverer=SinkSender(),
        metrics=Metrics(), room=room,
    )
    return {s.name: s.call for s in specs if s.name in _TOOLS}


@pytest.mark.parametrize("tool", _TOOLS)
def test_no_string_in_the_closure_carries_a_dash(tool):
    call = _calls()[tool]
    lines, first = inspect.getsourcelines(call)
    tree = ast.parse(textwrap.dedent("".join(lines)))
    offenders = [
        (first + node.lineno - 1, node.value[:60])
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
        and _DASH.search(node.value)
    ]
    assert offenders == [], f"{tool}: a string it can return carries a dash: {offenders}"


def _shared_payloads() -> dict[str, object]:
    return {
        "tools._X_OFF": _X_OFF,
        "tools._X_NOTES[ok]": {"note": _X_NOTES["ok"]},
        "tools._LINKEDIN_OFF": _LINKEDIN_OFF,
        "tools._LINKEDIN_FAILED": _LINKEDIN_FAILED,
        "tools._LINKEDIN_UNASKED": _LINKEDIN_UNASKED,
        "tools._URL_AND_LINK_DIFFER": _URL_AND_LINK_DIFFER,
        "tools._LINKEDIN_READ_NOTES[ok]": {"note": _LINKEDIN_READ_NOTES["ok"]},
        "tools._LINKEDIN_SEARCH_NOTES[ok]": {"note": _LINKEDIN_SEARCH_NOTES["ok"]},
        "tools._INSTAGRAM_OFF": _INSTAGRAM_OFF,
        "tools._INSTAGRAM_FAILED": _INSTAGRAM_FAILED,
        "results.UNAVAILABLE": results.UNAVAILABLE,
        "results.NOTHING_FOUND": results.NOTHING_FOUND,
        "results.AMBIGUOUS": results.AMBIGUOUS,
        "results.NO_ACCOUNT": results.NO_ACCOUNT,
        "results.REFUSED": results.REFUSED,
        "results.NO_SUCH_HANDLE": results.NO_SUCH_HANDLE,
        "results.not_set_up(instagram)": results.not_set_up("instagram"),
        "results.not_set_up(x)": results.not_set_up("x"),
        "render.STORY_FRAMING": {"note": render.STORY_FRAMING},
        "render.STORY_READ_FRAMING": {"note": render.STORY_READ_FRAMING},
        "render.STORY_UNSEEN_FRAMING": {"note": render.STORY_UNSEEN_FRAMING},
        "render.SEARCH_FRAMING": {"note": render.SEARCH_FRAMING},
        "instagram_client.SEARCH_NOTHING_FOUND": instagram_client.SEARCH_NOTHING_FOUND,
        "render.POST_FRAMING": {"note": render.POST_FRAMING},
        "render.POST_READ_FRAMING": {"note": render.POST_READ_FRAMING},
        "render.POST_UNSEEN_FRAMING": {"note": render.POST_UNSEEN_FRAMING},
        "render.POST_NOT_READ_FRAMING": {"note": render.POST_NOT_READ_FRAMING},
        "render.POST_MIXED_FRAMING": {"note": render.POST_MIXED_FRAMING},
        "render.STORY_NOT_READ_FRAMING": {"note": render.STORY_NOT_READ_FRAMING},
        "render.STORY_MIXED_FRAMING": {"note": render.STORY_MIXED_FRAMING},
        "render._PAST_THE_CAP": {"note": render._PAST_THE_CAP},
        # What an item line says when it was not seen: inside the wrap, but
        # text the model reads all the same.
        **{f"render._NOT_SEEN[{k}]": {"note": v} for k, v in render._NOT_SEEN.items()},
        **{f"render._STORY_NOT_SEEN[{k}]": {"note": v} for k, v in render._STORY_NOT_SEEN.items()},
        "instagram_client.POST_NOTHING_FOUND": instagram_client.POST_NOTHING_FOUND,
        "instagram_client.POST_UNSUPPORTED": instagram_client.POST_UNSUPPORTED,
        # `media_fetch`'s answer to an Instagram page link: it routes the
        # model to `social_fetch`, so it is a social note in all but tool.
        "tools._INSTAGRAM_PAGE_LINK": {"note": _INSTAGRAM_PAGE_LINK},
        "tools._INSTAGRAM_MOBILE_PAGE_LINK": {"note": _INSTAGRAM_MOBILE_PAGE_LINK},
        # `web_fetch`'s answer to the same links.
        "tools._WEB_FETCH_INSTAGRAM_PAGE": {"note": _WEB_FETCH_INSTAGRAM_PAGE},
        "tools._WEB_FETCH_INSTAGRAM_MOBILE_PAGE": {
            "note": _WEB_FETCH_INSTAGRAM_MOBILE_PAGE,
        },
    }


@pytest.mark.parametrize("name", sorted(_shared_payloads()))
def test_no_shared_payload_note_carries_a_dash(name):
    note = _shared_payloads()[name]["note"]  # type: ignore[index]
    assert not _DASH.search(note), f"{name}: {note!r}"


async def test_the_notes_actually_returned_on_the_refusal_paths_carry_no_dash():
    """The behavioural half, for the paths reachable with no backend: the
    source scan above says what COULD be returned, this reads what IS."""
    calls = _calls()
    outs = [
        await calls["social_fetch"](platform="x", handle="not a name!", what="profile"),
        await calls["social_fetch"](link="https://x.com/synth_example/status/1", what="posts"),
        await calls["social_fetch"](link="https://www.instagram.com/p/SynthPost01/"),
        await calls["social_fetch"](link="https://evil.example/p/SynthPost01/"),
        await calls["social_fetch"](link="https://linkedin.com/in/synth-example/"),
        await calls["social_fetch"](link="https://linkedin.com/posts/synth-example/"),
        await calls["social_fetch"](
            link="https://www.instagram.com/p/SynthPost01/",
            url="https://www.instagram.com/p/SynthPost02/",
        ),
        await calls["social_search"](platform="x", query=""),
        await calls["social_search"](platform="linkedin", query="Taylor Example"),
        await calls["social_search"](platform="instagram", query="example"),
    ]
    for out in outs:
        assert "note" in out, out
        assert not _DASH.search(out["note"]), out["note"]


async def test_a_refusal_in_a_turn_nobody_asked_for_carries_no_dash():
    """The asked-turn refusal for a story, a post and a reel."""
    room = Room(platform="signal", conversation_id="g1", roster_source=None, persons=_NoPersons())
    specs = ToolRegistry(zone=HONG_KONG).specs(
        store=_NoStore(), conversation_id="g1", conversation_type="group",
        persons=_NoPersons(), deliverer=SinkSender(),
        metrics=Metrics(), room=room, fire_turn=True,
    )
    read = next(s.call for s in specs if s.name == "social_fetch")
    for arg in (
        {"link": "https://www.instagram.com/reel/SynthReel01/"},
        {"platform": "instagram", "handle": "example_friend", "what": "story"},
    ):
        out = await read(**arg)
        assert out["status"] == "refused"
        assert not _DASH.search(out["note"]), out["note"]
