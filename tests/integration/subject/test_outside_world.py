"""A story's small invented internet, asked by Nora's own clients behind the isolation guard."""

from __future__ import annotations

import base64
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from textwrap import dedent, indent

import pytest
from yarl import URL

from evals.outcome import PASS, UNKNOWN
from evals.outside import outside_world
from nora.infra.preview import OpenGraphPreviewSource
from nora.infra.routes import RouteClient
from nora.infra.routes.places import Place
from nora.infra.search import ExaSearchProvider, FirecrawlFetcher, TavilySearchProvider
from nora.infra.social.bridge_client import OpenCliBridgeClient
from nora.infra.social.instagram_client import InstagramSocialClient
from nora.subject.eval_evidence import read_events
from tests.builders import HONG_KONG
from tests.integration.subject.eval_runner_support import (
    CUT_MS,
    WORLD,
    GeneratedModel,
    case,
    check,
    evidence_run,
    runner,
    say,
)

NOON = datetime.fromisoformat("2030-03-05T12:00:00+08:00")
SEARCH = {"exa": ExaSearchProvider(api_key="generated"),
          "tavily": TavilySearchProvider(api_key="generated")}
PAGES = SEARCH | {"firecrawl": FirecrawlFetcher(url="http://firecrawl-relay:3002")}


class Clock:
    """The test's own time, moved by hand."""

    def __init__(self, at: datetime = NOON) -> None:
        self.at = at

    def __call__(self) -> datetime:
        return self.at


@pytest.fixture
def world(tmp_path):
    def build(text: str, clock=None):
        (tmp_path / "outside.yaml").write_text(dedent(text), encoding="utf-8")
        return outside_world(tmp_path, clock or Clock())
    return build


def _open(built):
    return built.http.open("sqlite://")


def _gaps(tmp_path):
    return [row for row in read_events(next(tmp_path.glob("capture/*")))
            if row["kind"] == "world.unavailable"]


@pytest.mark.parametrize("name", SEARCH)
async def test_a_search_is_found_empty_or_down_as_the_real_client_says_it(world, name):
    built = world("""
        - service: web_search
          asks: [{words: [last tram, depot]}, {words: [尾班, 電車]}]
          state: ok
          answer: {url: "https://tram.example/hours", last_tram: "23:40", night_lines: []}
        - {service: web_search, asks: {words: [glass museum, 2030]}, state: nothing}
        - {service: web_search, asks: {words: harbour fair}, state: down}
        """)
    async with _open(built):
        for query in ("When is the LAST tram from the depot?", "電車尾班幾點"):
            found = await SEARCH[name].search(query=query)
            assert found["status"] == "ok"
            assert found["results"][0]["url"] == "https://tram.example/hours"
            assert "last tram: 23:40\nnight lines: none" in found["results"][0]["content"]
        assert (await SEARCH[name].search(query="2030 glass museum"))["status"] == "nothing_found"
        assert (await SEARCH[name].search(query="harbour fair"))["status"] == "unavailable"


@pytest.mark.parametrize("name", PAGES)
async def test_a_page_is_read_missing_or_down_as_the_real_client_says_it(world, name):
    built = world("""
        - service: web_page
          asks: {url: https://www.tram.example/hours/}
          state: ok
          answer: {title: Tram hours, summary: Last tram 23:40., day_pass: 30}
        - {service: web_page, asks: {url: https://tram.example/old}, state: nothing}
        - {service: web_page, asks: {url: https://tram.example/map}, state: down}
        """)
    async with _open(built):
        page = await PAGES[name].fetch(url="https://tram.example/hours")
        assert (page["status"], page["text"]) == (
            "ok", "Tram hours\nLast tram 23:40.\nday pass: 30")
        gone = await PAGES[name].fetch(url="https://tram.example/old")
        assert gone["status"] == "nothing_found"
        down = await PAGES[name].fetch(url="https://tram.example/map")
        assert down["status"] == "unavailable"


async def test_a_page_opened_directly_gives_a_link_preview(world):
    built = world("""
        - service: web_page
          asks: {url: https://tram.example/hours}
          state: ok
          answer: {title: "Tram <hours>", summary: Last tram 23:40.}
        """)
    async with _open(built):
        card = await OpenGraphPreviewSource().preview_for(url="https://tram.example/hours")
        assert card is not None and card.title == "Tram <hours>"


INSTAGRAM = """
    - service: instagram
      asks: {account: quiet.kiln, number: "70010"}
      state: ok
      answer:
        name: Ada Kiln
        bio: Pots and glazes
        followers: 12
        posts:
          - {code: KilnOne, posted_at: "2030-03-04T09:00:00+08:00", caption: First firing}
          - {posted_at: "2030-03-05T13:00:00+08:00", caption: Second firing, kind: reel}
        stories:
          - {posted_at: "2030-03-04T18:00:00+08:00", caption: Kiln is hot,
             image_description: A red kiln door}
    - {service: instagram, asks: {account: gone.potter}, state: nothing}
    - {service: instagram, asks: {account: shy.potter, number: "70020"}, state: down}
    - {service: instagram, asks: {url: https://www.instagram.com/p/Removed/}, state: nothing}
    """


async def _instagram(what: str, target: str):
    client = InstagramSocialClient(base_url="http://instagram-bridge:18082", zone=HONG_KONG)
    return await client.read(platform="instagram", what=what, target=target, limit=5)


async def test_an_instagram_account_answers_every_read_of_the_real_client(world):
    client = InstagramSocialClient(base_url="http://instagram-bridge:18082", zone=HONG_KONG)
    async with _open(world(INSTAGRAM)):
        assert (await client.igid_for_username(username="quiet.kiln")).igid == "70010"
        assert (await client.igid_for_username(username="gone.potter")).status == "none"
        assert (await client.igid_for_username(username="shy.potter")).status == "unavailable"
        assert "quiet.kiln" in (await _instagram("search", "Ada Kiln"))["text"]
        profile = await _instagram("profile", "70010")
        assert profile["status"] == "ok" and "Pots and glazes" in profile["text"]
        assert "First firing" in (await _instagram("post", "KilnOne"))["text"]
        assert (await _instagram("post", "Removed"))["status"] == "nothing_found"
        assert (await _instagram("posts", "70020"))["status"] == "unavailable"


async def test_instagram_shows_what_is_up_at_the_tests_own_time(world):
    clock = Clock()
    async with _open(world(INSTAGRAM, clock)):
        assert [row["link"] for row in (await _instagram("posts", "70010"))["posts"]] == [
            "https://www.instagram.com/p/KilnOne/"]
        story = await _instagram("story", "70010")
        assert "Kiln is hot" in story["text"] and "A red kiln door" in story["text"]
        clock.at = NOON + timedelta(hours=6)  # the story's 24 hours have just ended
        assert (await _instagram("story", "70010"))["status"] == "nothing_found"
        reel, first = (await _instagram("posts", "70010"))["posts"]
        assert first["link"] == "https://www.instagram.com/p/KilnOne/"
        code = reel["link"].removeprefix("https://www.instagram.com/reel/").strip("/")
        assert "Second firing" in (await _instagram("post", code))["text"]


def _kiln(at: datetime) -> str:
    """An account whose one post is five hours old and its one story three, at `at`."""
    post, story = (at - timedelta(hours=hours, minutes=30) for hours in (5, 3))
    return f"""
        - service: instagram
          asks: {{account: quiet.kiln, number: "70010"}}
          state: ok
          answer:
            posts: [{{code: KilnOne, posted_at: "{post.isoformat()}", caption: Fired}}]
            stories: [{{posted_at: "{story.isoformat()}", caption: Hot}}]
        """


async def test_an_age_is_told_by_the_clock_given_and_by_the_real_one_without(world):
    now = datetime.now(UTC)
    said = []
    for at, clock in ((now, {}), (NOON, {"clock": Clock()})):
        client = InstagramSocialClient(base_url="http://instagram-bridge:18082", **clock,
            zone=HONG_KONG)

        async def read(what, target, client=client):
            return await client.read(platform="instagram", what=what, target=target, limit=5)

        async with _open(world(_kiln(at), Clock(at))):
            said.append(((await read("posts", "70010"))["posts"][0]["text"],
                         (await read("post", "KilnOne"))["text"],
                         (await read("story", "70010"))["text"]))
    real, moved = said
    assert real == moved
    assert ["5h ago" in moved[0], "5h ago" in moved[1], "3h ago" in moved[2]] == [True] * 3


async def test_a_trial_tells_the_age_of_a_post_at_its_own_time(
    world, tmp_path, clean_pg_url, pg_template, monkeypatch,
):
    monkeypatch.setenv("OMNIROUTE_API_KEY", "generated-token")
    monkeypatch.setenv("MEDIA_ENCRYPTION_KEY", base64.b64encode(bytes(range(32))).decode())
    world(_kiln(datetime.fromtimestamp(CUT_MS / 1000, UTC)))
    built = replace(WORLD, outside=outside_world(tmp_path).outside)
    model = GeneratedModel(first_tool=("social_fetch", {
        "platform": "instagram", "what": "posts", "handle": "quiet.kiln"}))
    with evidence_run(tmp_path):
        await runner(clean_pg_url, pg_template, model, tmp_path, overrides={
            "social.enabled": True, "social.instagram.enabled": True,
        }).run(case((say("ask", text="what did quiet.kiln post on instagram?"),),
                    (check("ask", "outcome", **{"is": "delivered"}),), world=built))
    told = str([message for request in model.requests for message in request["messages"]
                if message["role"] == "tool"])
    assert "5h ago" in told


async def test_a_long_post_list_continues_at_the_cursor(world):
    posts = "\n".join(f'- {{code: Pot{n:02}, posted_at: "2030-03-01T{n:02}:00:00+08:00"}}'
                      for n in range(14))
    text = ("- service: instagram\n  asks: {account: quiet.kiln, number: 70010}\n  state: ok\n"
            "  answer:\n    posts:\n" + indent(posts, "      ") + "\n")
    client = InstagramSocialClient(base_url="http://instagram-bridge:18082", zone=HONG_KONG)
    async with _open(world(text)):
        first = await _instagram("posts", "70010")
        rest = await client.read(platform="instagram", what="posts", target="70010", limit=5,
                                 cursor=first["next_cursor"])
    assert (len(first["posts"]), len(rest["posts"]), rest["next_cursor"]) == (12, 2, None)


ROUTES = """
    - service: place
      asks: {words: Kiln Yard}
      state: ok
      answer: {name: Kiln Yard, lat: 22.3, lng: 114.1, rating: 4.5, hours: "18:00-13:00",
               payment: Cash only}
    - {service: place, asks: {words: Lost Yard}, state: nothing}
    - service: route
      asks: {from: [Tram Depot, 電車廠], to: Kiln Yard, mode: transit}
      state: ok
      answer:
        minutes: 25
        km: 6.4
        steps: [{line: T9, vehicle: TRAM, from: Tram Depot, depart: "19:05", to: Kiln Yard,
                 arrive: "19:30", towards: East, stops: 8}]
    - {service: route, asks: {from: Tram Depot, to: Kiln Yard, mode: walk}, state: nothing}
    - {service: route, asks: {from: Tram Depot, to: Harbour Fair}, state: down}
    """


async def test_a_route_is_found_absent_or_down_as_the_real_client_says_it(world):
    client = RouteClient(api_key="generated")
    async with _open(world(ROUTES)):
        found = await client.route("電車廠", "Kiln Yard")
        assert (found["status"], found["duration_seconds"], found["distance_meters"]) == (
            "ok", 1500, 6400)
        assert found["legs"] == [{
            "line": "T9", "vehicle": "TRAM", "departure_stop": "Tram Depot",
            "departure_time": "19:05", "arrival_stop": "Kiln Yard", "arrival_time": "19:30",
            "headsign": "East", "stop_count": 8}]
        assert found["destination_info"] == {"rating": 4.5, "open_now": True}
        # A saved place never reaches the place search: its coordinates alone find the entry.
        saved = {"studio": Place("saved", "Studio", "", 22.3001, 114.1001)}
        assert (await client.route("Tram Depot", "studio", local_places=saved))["status"] == "ok"
        on_foot = await client.route("Tram Depot", "Kiln Yard", mode="WALK")
        assert on_foot["status"] == "no_route"
        assert (await client.route("Tram Depot", "Harbour Fair"))["status"] == "unavailable"
        assert (await client.place_read("Lost Yard"))["status"] == "not_found"
        # What the place search cannot say is found on the web.
        found = await SEARCH["exa"].search(query="kiln yard cash or card")
        assert "payment: Cash only" in found["results"][0]["content"]


async def test_a_search_finds_a_rate_and_a_route_that_is_only_words(world):
    built = world("""
        - {service: exchange, asks: {base: AAA, target: BBB}, state: ok, answer: {rate: 5.5}}
        - {service: exchange, asks: {base: CCC, target: BBB}, state: down}
        - service: route
          asks: {words: [ferry, Depot, Yard]}
          state: ok
          answer: {last_departure: "19:53"}
        """)
    async with _open(built):
        rate = await SEARCH["exa"].search(query="200 AAA to BBB")
        assert "AAA BBB\nrate: 5.5" in rate["results"][0]["content"]
        assert (await SEARCH["exa"].search(query="CCC to BBB"))["status"] == "unavailable"
        ferry = await SEARCH["exa"].search(query="last ferry Depot to Yard")
        assert "last departure: 19:53" in ferry["results"][0]["content"]


async def test_other_social_sites_are_down_or_empty(world):
    client = OpenCliBridgeClient()
    built = world("""
        - {service: x, asks: {words: [final, whistle]}, state: down}
        - {service: linkedin, asks: {words: kiln}, state: nothing}
        """)
    async with _open(built):
        async def read(platform, target):
            return (await client.read(
                platform=platform, what="search", target=target, limit=5))["status"]

        assert await read("x", "final whistle") == "unavailable"
        assert await read("linkedin", "kiln") == "nothing_found"


async def test_from_and_until_follow_the_tests_own_clock(world):
    built = world("""
        - {service: web_search, state: down, until: "2030-03-05T13:00:00+08:00"}
        - {service: web_search, asks: {words: tram}, state: nothing,
           from: 2030-03-05T13:00:00+08:00}
        """, clock := Clock())
    async with _open(built):
        assert (await SEARCH["exa"].search(query="tram"))["status"] == "unavailable"
        clock.at = NOON + timedelta(hours=1)
        assert (await SEARCH["exa"].search(query="tram"))["status"] == "nothing_found"


async def test_what_is_not_listed_is_a_recorded_gap_and_never_leaves(world, tmp_path):
    route = RouteClient(api_key="generated")
    with evidence_run(tmp_path):
        async with _open(world(INSTAGRAM)) as env:
            assert (await SEARCH["exa"].search(query="tram depot"))["status"] == "unavailable"
            page = await PAGES["firecrawl"].fetch(url="https://real.example/page?key=secret")
            assert page["status"] == "unavailable"
            assert (await _instagram("search", "somebody else"))["status"] == "unavailable"
            assert (await route.route("Depot", "Yard"))["status"] == "unavailable"
            assert env.denied == []  # answered here, before any connection was tried
    assert {row["reason"] for row in _gaps(tmp_path)} == {
        "not in outside.yaml: web_search «tram depot»",
        "not in outside.yaml: web_page «https://real.example/page»",
        "not in outside.yaml: instagram «somebody else»",
        "not in outside.yaml: place «Depot»", "not in outside.yaml: place «Yard»"}


async def test_a_picture_is_down_by_the_entry_that_shows_it_and_a_gap_where_none_does(world):
    outside = world(INSTAGRAM).outside

    def answer(name):
        return outside.answer("GET", URL(f"https://scontent.cdninstagram.com/outside/{name}"), b"")

    assert answer("KilnOne")[0] == "outside:1"
    assert answer("KilnTwo").startswith("not in outside.yaml: instagram")


@pytest.mark.parametrize("asked,verdict", [("tram", PASS), ("ferry", UNKNOWN)])
async def test_a_trial_runs_the_outside_on_its_own_clock_and_a_gap_never_fails_it(
    world, tmp_path, clean_pg_url, pg_template, monkeypatch, asked, verdict,
):
    monkeypatch.setenv("TAVILY_API_KEY", "generated-token")
    monkeypatch.setenv("OMNIROUTE_API_KEY", "generated-token")
    monkeypatch.setenv("MEDIA_ENCRYPTION_KEY", base64.b64encode(bytes(range(32))).decode())
    cut = datetime.fromtimestamp(CUT_MS / 1000, UTC)
    world(f"""
        - service: web_search
          asks: {{words: tram}}
          state: ok
          answer: {{summary: Last tram 23:40.}}
          from: "{cut.isoformat()}"
          until: "{(cut + timedelta(hours=1)).isoformat()}"
        """)
    built = replace(WORLD, outside=outside_world(tmp_path).outside)  # no clock: the trial's own
    model = GeneratedModel(first_tool=("web_search", {"query": asked}))
    with evidence_run(tmp_path):
        trial = await runner(clean_pg_url, pg_template, model, tmp_path, overrides={
            "search.enabled": True, "search.provider": "tavily",
        }).run(case((say("ask"),), (check("ask", "outcome", **{"is": "delivered"}),),
                    world=built))
    assert trial.verdict == verdict, trial
    told = str([message for request in model.requests for message in request["messages"]
                if message["role"] == "tool"])
    assert ("Last tram 23:40." in told) is (verdict == PASS)


@pytest.mark.parametrize("text,reason", [
    ("service: web_search", "must be a list"),
    ("- {service: fax, state: down}", "unknown service"),
    ("- {service: gif, asks: {words: a}, state: ok, answer: {b: c}}", "no translator yet"),
    ("- {service: web_page, state: broken}", "state must be one of"),
    ("- {service: web_page, asks: {url: a}, state: ok}", "say something"),
    ("- {service: web_page, asks: {url: a}, state: ok, answer: {b: {c: d}}}", "must be plain"),
    ("- {service: web_page, asks: {url: a}, state: down, answer: {b: c}}", "has no answer"),
    ("- {service: web_page, state: ok, answer: {b: c}}", "must say what it is asked"),
    ("- {service: web_page, asks: {words: a}, state: down}", "asks of web_page must be {url}"),
    ("- {service: weather, asks: {place: Kiln Yard}, state: down}", "Hong Kong as a whole"),
    ("- {service: weather, state: nothing}", "never finds nothing"),
    ("- {service: weather, state: ok, answer: {condition: Dry}}", "needs temp_c"),
    ("- {service: web_page, state: down, from: '2030-03-05T12:00:00'}", "offset"),
    ("- {service: web_page, state: down, from: 2030-03-05T12:00:00+08:00, "
     "until: 2030-03-05T12:00:00+08:00}", "before until"),
    ("- {service: route, asks: {from: a, to: b}, state: ok, "
     "answer: {minutes: 5, steps: [{line: T9, depart: 19:05}]}}", "in quotes"),
    ("- {service: instagram, asks: {account: a b}, state: down}", "not an account name"),
    ("- {service: instagram, asks: {account: a.b}, state: ok, answer: {photos: []}}",
     "unknown photos"),
])
def test_an_entry_that_is_wrong_is_refused_with_its_reason(world, text, reason):
    with pytest.raises(ValueError, match=reason):
        world(text)
