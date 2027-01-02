"""`social_fetch` by HANDLE and by LINK, end to end below the model.
The tool parses a pasted link with the one link parser (`nora.domain.instagram_links`),
the REAL router resolves a username through the REAL client's exact lookup and decides
reach through the REAL person index and room policy, and the REAL client reads the bridge.
Every name, handle, shortcode and id here is synthetic."""

from __future__ import annotations

import copy
import json
import re
import typing
from functools import partial
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from nora.agent.registry import ToolRegistry
from nora.agent.room import Room
from nora.agent.tool_deps import (
    SocialWebDeps,
    ToolCollaborators,
)
from nora.infra.social import (
    EXCEPTION_ROUTES,
    InstagramSocialClient,
    PersonsSubjectIndex,
    SocialRouter,
)
from nora.obs.metrics import Metrics
from nora.persons import load_persons
from nora.policy import Conversation, Policy
from nora.testing import FakeRosterSource
from tests.builders import HONG_KONG
from tests.fakes import SinkSender

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "instagram_bridge"

_U_QUINN = "00000000-0000-4000-8000-000000000001"
_U_ROBIN = "00000000-0000-4000-8000-000000000002"
_U_RIVER = "00000000-0000-4000-8000-000000000004"
_U_ZED = "00000000-0000-4000-8000-000000000005"
_U_SOL = "00000000-0000-4000-8000-000000000006"

#: Every id in this world. None may appear in anything the model is handed
#: (R-18): igids and fbids are Instagram's, the person ids are Nora's.
_IDS = (
    "10000001", "100000000000001", "10000002", "100000000000002",
    "10000003", "100000000000003", "10000004", "100000000000004",
    "10000005", "100000000000005", "10000006", "100000000000006",
    "10000099", "100000000000099", "p_quinn", "p_robin", "p_river", "p_zed", "p_sol",
)

_IDENTITY = f'''
[persons.p_quinn]
name = "Quinn"
[[persons.p_quinn.signal]]
uuid = "{_U_QUINN}"
[[persons.p_quinn.instagram]]
username = "example_friend"
fbid = "100000000000001"
igid = "10000001"

[persons.p_robin]
name = "Robin"
[[persons.p_robin.signal]]
uuid = "{_U_ROBIN}"
[[persons.p_robin.instagram]]
label = "personal"
fbid = "100000000000002"
igid = "10000002"
[[persons.p_robin.instagram]]
label = "work"
fbid = "100000000000003"
igid = "10000003"

[persons.p_river]
name = "River"
[[persons.p_river.signal]]
uuid = "{_U_RIVER}"
[[persons.p_river.instagram]]
fbid = "100000000000004"
igid = "10000004"

[persons.p_zed]
name = "Zed"
[[persons.p_zed.signal]]
uuid = "{_U_ZED}"
[[persons.p_zed.instagram]]
fbid = "100000000000005"
igid = "10000005"

[persons.p_sol]
name = "Sol"
[[persons.p_sol.signal]]
uuid = "{_U_SOL}"
[[persons.p_sol.instagram]]
fbid = "100000000000006"
igid = "10000006"
'''

#: The accounts the fake bridge's username lookup holds. `some.stranger` is
#: in nobody's identity entry: a real account Nora knows nothing about.
_ACCOUNTS = {
    "example_friend": ("10000001", "100000000000001"),
    "robin.personal": ("10000002", "100000000000002"),
    "robin.work": ("10000003", "100000000000003"),
    "river.example": ("10000004", "100000000000004"),
    "zed.example": ("10000005", "100000000000005"),
    "sol.example": ("10000006", "100000000000006"),
    "some.stranger": ("10000099", "100000000000099"),
}

def _roster(*uuids: str) -> tuple[frozenset[str], ...]:
    return tuple(frozenset({u}) for u in uuids)


#: `g1`, where the questions are asked unless a test says otherwise: Quinn,
#: Robin and River are in the chat. Zed and Sol are not.
_ROSTER = {"g1": _roster(_U_QUINN, _U_ROBIN, _U_RIVER)}
#: Quinn and Robin are listed (Tier 0); River is in the chat and listed
#: nowhere.
_G1 = Conversation(
    platform="signal", ids=frozenset({"g1"}), persons=frozenset({"p_quinn", "p_robin"}),
)
#: Another room, listing Zed: Zed is Tier 0 THROUGH IT and is not on g1's
#: roster, the cross-room case.
_G2 = Conversation(platform="signal", ids=frozenset({"g2"}), persons=frozenset({"p_zed"}))
#: An open room (`persons = "*"`), which admits anyone and lists nobody. Sol
#: is a member of it and of nothing else, so it is the only room that could
#: make Sol Tier 0, and it must not.
_OPEN = Conversation(platform="signal", ids=frozenset({"open"}), persons=None)

_REEL = "https://www.instagram.com/reel/SynthReel01/"
_POST = "https://www.instagram.com/p/SynthPost01/"


def _fixture(name: str) -> dict:
    return json.loads((_FIXTURES / name).read_text())


def _story_link(username: str) -> str:
    return f"https://www.instagram.com/stories/{username}/3000000000000000001/"


class FakeBridge:
    """The instagram-bridge's read routes on a CATCH-ALL, so any request at
    all is recorded before it is answered. `calls` holds `(method, path with
    query)`."""

    _ACCOUNT = re.compile(r"/accounts/([0-9]+)")
    _STORY = re.compile(r"/accounts/([0-9]+)/story")
    _POSTS = re.compile(r"/posts/([A-Za-z0-9_-]+)")
    _USERNAME = re.compile(r"@?[A-Za-z0-9._]{1,30}")

    def __init__(self) -> None:
        self.timeline = _fixture("items_ok.json")
        self.account = _fixture("account_ok.json")
        self.story = _fixture("story_found.json")
        self.posts: dict[str, dict] = {
            "SynthReel01": _fixture("posts_carousel_ok.json"),
            "SynthPost01": _fixture("posts_carousel_ok.json"),
            "SynthGone01": _fixture("posts_not_found_404.json"),
            "SynthLongCode01": _fixture("posts_long_shortcode_501.json"),
            "SynthRefused1": _fixture("posts_upstream_rejected_502.json"),
        }
        #: When set, the username route answers these rows whatever it was
        #: asked: a bridge that broke its own exact-match contract.
        self.lookup_items: list[dict] | None = None
        self.calls: list[tuple[str, str]] = []

    @staticmethod
    def _answer(fx: dict) -> web.Response:
        return web.json_response(fx["body"], status=fx["status"])

    def _lookup(self, request: web.Request) -> web.Response:
        username = request.query.get("username", "")
        if not self._USERNAME.fullmatch(username):
            return self._answer(_fixture("accounts_by_username_bad_username_400.json"))
        body = copy.deepcopy(_fixture("accounts_by_username_found.json")["body"])
        if self.lookup_items is not None:
            body["items"] = self.lookup_items
            return web.json_response(body)
        wanted = username.removeprefix("@").lower()
        body["items"] = [
            {**body["items"][0], "username": name, "igid": igid, "fbid": fbid}
            for name, (igid, fbid) in _ACCOUNTS.items() if name.lower() == wanted
        ]
        return web.json_response(body)

    async def handle(self, request: web.Request) -> web.Response:
        self.calls.append((request.method, request.path_qs))
        if request.method != "GET":
            return web.Response(status=405, text="405 method not allowed")
        if request.path == "/accounts" and "username" in request.query:
            return self._lookup(request)
        if re.fullmatch(r"/accounts/[0-9]+/items", request.path):
            return self._answer(
                _fixture("items_last_page.json") if request.query.get("after") else self.timeline
            )
        if self._STORY.fullmatch(request.path):
            return self._answer(self.story)
        if self._ACCOUNT.fullmatch(request.path):
            return self._answer(self.account)
        if (m := self._POSTS.fullmatch(request.path)) and m.group(1) in self.posts:
            return self._answer(self.posts[m.group(1)])
        return web.Response(status=404, text="404 page not found")


@pytest.fixture
async def bridge():
    fake = FakeBridge()
    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", fake.handle)
    server = TestServer(app)
    await server.start_server()
    yield fake, str(server.make_url("")).rstrip("/")
    await server.close()


@pytest.fixture
def persons(tmp_path):
    path = tmp_path / "identity.toml"
    path.write_text(_IDENTITY)
    return load_persons(path)


class _NoStore:
    async def recent(self, *, conversation_id: str, limit: int):
        return []


@pytest.fixture
def world(bridge, persons):
    """`make(**turn) -> (fake_bridge, social_fetch)`: production router, person index,
    username lookup and client over one fake bridge, wired the way the composition root
    wires them."""
    fake, root = bridge

    def make(*, room_id: str = "g1", roster: dict | None = None, tagger: str = "p_quinn",
             as_spec: bool = False, **turn):
        client = InstagramSocialClient(base_url=root, timeout_seconds=5.0, zone=HONG_KONG)
        router = SocialRouter(
            default=None,
            exceptions=dict.fromkeys(EXCEPTION_ROUTES, client),
            subjects=PersonsSubjectIndex(persons, Policy(conversations=(_G1, _G2, _OPEN))),
            accounts=client,
        )
        room = Room(
            platform="signal", conversation_id=room_id,
            roster_source=FakeRosterSource(groups=roster or _ROSTER),
            persons=persons, tagger=persons.by_person[tagger],
        )
        specs = ToolRegistry(
                    zone=HONG_KONG,
                    collaborators=ToolCollaborators(social_web=SocialWebDeps(social_source=router)),
                ).specs(
            store=_NoStore(), conversation_id=room_id, conversation_type="group",
            persons=persons, deliverer=SinkSender(),
            metrics=Metrics(), room=room, **turn,
        )
        spec = next(s for s in specs if s.name == "social_fetch")
        return fake, (spec if as_spec else partial(spec.call, platform="instagram"))

    return make


def _lookup(username: str) -> tuple[str, str]:
    return ("GET", f"/accounts?username={username}")


def _inside_the_wrap(text: str, needle: str) -> bool:
    opening = re.match(r"<([a-z_]+)\b[^>]*>", text)
    assert opening, text
    return needle in text[opening.end():text.rindex(f"</{opening.group(1)}>")]


def _no_ids(out: dict) -> None:
    wire = json.dumps(out, ensure_ascii=False)
    for identifier in _IDS:
        assert identifier not in wire, identifier


# ---- a profile, by handle or by link ------------------------------------------


# ---- a story, by handle or by link: Tier 0 on the igid it named ---------------


# ---- one post or reel, by link -------------------------------------------------


# ---- a turn nobody asked for ----------------------------------------------------


_UNASKED = [{"fire_turn": True}, {"dream_adaptor": "proactive"}]


# ---- what the tool refuses before anything ---------------------------------------


#: Hostile links as somebody pastes them into the tool. Not one may reach the bridge.
_HOSTILE = [
    "https://evil.example/reel/SynthReel01/",
    "https://www.instagram.com/reel/bad%20code/",
    "https://www.instagram.com/reel/bad.code/",
    "https://www.instagram.com:8443/reel/SynthReel01/",
    "https://someone:secret@www.instagram.com/reel/SynthReel01/",
    "javascript://www.instagram.com/reel/SynthReel01/",
    "https://www.instagram.com/stories/example_friend/notdigits",
    "https://www.instagram.com/stories/bad/user/name/1",
    "https://www.instagram.com/explore/",
    "https://www.instagram.com/reel/SynthReel01/extra/",
    "/reel/SynthReel01/",
    "not a url at all",
    "https://www.instagram.com.evil.x/reel/SynthReel01/",
    "https://m.instagram.com/reel/SynthReel01/",
    "https://instagr.am/reel/SynthReel01/",
    "https://www.instagram.com./reel/SynthReel01/",
    "https://www.instagram.com/reel/SynthReel01;params/",
    "https://evil.example\\@www.instagram.com/reel/SynthReel01/",
    "https://www.instagram.com\\@evil.example/reel/SynthReel01/",
    "https://www.іnstagram.com/reel/SynthReel01/",
    "https://www.instagram.com/reel/Ｓｙｎｔｈ/",
    "https://www.instagram.com/stories/example_friend/３3000000000000000001",
    "https://www.instagram.com/ｒｅｅｌ/SynthReel01/",
    # Suffix and substring hosts: a host check by `endswith` or `in` passes
    # each of these.
    "https://notinstagram.com/p/SynthPost01/",
    "https://evil-instagram.com/example_friend/",
    "https://evil.example/www.instagram.com/p/SynthPost01/",
    "https://www.instagram.com/stories/10000001/3000000000000000001/",
    "https://www.instagram.com/10000001/",
    # A saved highlight is addressed by the highlight's id, not an account,
    # and `highlights` would otherwise read as a story by `@highlights`.
    "https://www.instagram.com/stories/highlights/17800000000000001/",
    "https://www.instagram.com/stories/highlights/",
    # Key-shaped usernames: valid handle charset, refused by the egress
    # screen a typed handle gets, before the username leaves.
    "https://www.instagram.com/sk_live_abcdefghijklmnopqrstu/",
    "https://www.instagram.com/stories/sk_live_abcdefghijklmnopqrstu/3000000000000000001/",
]


# ---- `url` is `link` ------------------------------------------------------------
#
# A model calling from the deferred catalogue, before the schema is loaded,
# passes `url=`. Without such a parameter Strands drops it and the call fails
# «exactly one».


# ---- the client does not re-pick -------------------------------------------------


# ---- the surface -------------------------------------------------------------------


class _NoPersons:
    by_person: typing.ClassVar[dict] = {}

    def resolve(self, platform, sender_id):
        return None


# ---- a story by handle or link is scoped to THIS room -------------------------


# ---- a profile link with `what="story"`, and a story-ring link -----------------
