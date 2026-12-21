"""`web_fetch`'s own closure (DEC-116) — the egress screen, the unwired/raising
degradations, and that a refused/unwired call never reaches the provider.

Mirrors `tests/test_reminder_tools.py`'s lightweight `_tools` pattern: built
through `ToolRegistry.specs(...)`, no database, no real Tavily. `web_search`'s
provider-call path is covered by `tests/test_tavily.py`; this file is about the
closure IN `nora.agent.tools` that sits in front of it — the part
`tests/unit/test_tool_registry.py`/`tests/test_tools.py` (name, budget, tier)
and `tests/test_tavily.py` (provider behaviour) do not reach.
"""

from __future__ import annotations

from typing import Any

from nora.agent.registry import ToolRegistry
from nora.agent.room import Room
from nora.domain.models import PersonRef
from nora.infra.search import FetchChain, FirecrawlFetcher
from nora.obs.metrics import Metrics
from nora.testing.fakes import FakeBlobStore
from tests.fakes import SinkSender

MILES = PersonRef(person_id="miles", name="Miles Novak")


class _FakeStore:
    async def recent(self, *, conversation_id: str, limit: int):
        return []


class _FakePersons:
    def __init__(self, *refs: PersonRef) -> None:
        self.by_person = {ref.person_id: ref for ref in refs}

    def resolve(self, platform: str, sender_id: str):
        return None


class _FakeSearchProvider:
    """`SearchProvider` double that records every `fetch` call it actually
    receives — the probe a screen that refuses BEFORE the call needs, the same
    shape `web_search`'s own `calls == []` comment describes."""

    def __init__(self, *, raises: bool = False,
                 search: dict[str, Any] | None = None,
                 fetch: dict[str, Any] | None = None) -> None:
        self.fetch_calls: list[str] = []
        self._raises = raises
        # A fixed payload per verb, for the note tests at the bottom: the
        # shapes the real providers return, which carry no `note` on `ok` or
        # `nothing_found`.
        self._search = search
        self._fetch = fetch

    async def search(self, *, query: str) -> dict[str, Any]:
        if self._search is not None:
            return dict(self._search)
        return {"status": "ok", "results": []}

    async def fetch(self, *, url: str, max_chars: int | None = None) -> dict[str, Any]:
        self.fetch_calls.append(url)
        if self._raises:
            raise RuntimeError("boom")
        if self._fetch is not None:
            return dict(self._fetch)
        # `text`, NOT `content` — same Strands-envelope invariant as the real
        # providers (a dict carrying both `status` and `content` passes
        # through `_wrap_tool_result` unwrapped and reads as "empty"). The text
        # is RAW — the tool wraps each served slice itself.
        return {"status": "ok", "url": url, "text": "the page"}


def _room() -> Room:
    return Room(
        platform="signal", conversation_id="g1", roster_source=None,
        persons=_FakePersons(MILES), tagger=MILES,
    )


class _FakePages:
    """`FetchedPageStore` double keyed (conversation_id, url)."""

    def __init__(self) -> None:
        self.rows: dict = {}

    async def get(self, *, conversation_id, url, now):
        row = self.rows.get((conversation_id, url))
        return row if row is not None and row.expires_at > now else None

    async def put(self, *, page):
        self.rows[(page.conversation_id, page.url)] = page

    async def purge_expired(self, *, now, limit=20):
        gone = [k for k, r in self.rows.items() if r.expires_at <= now][:limit]
        keys = [self.rows.pop(k).blob_key for k in gone]
        held = {r.blob_key for r in self.rows.values()}
        return [k for k in dict.fromkeys(keys) if k not in held]


def _tools(*, search=None, metrics: Metrics | None = None,
           fetch=None, blobs=None, pages=None, **turn) -> dict:
    registry = ToolRegistry(
        search=search, fetch=fetch, blobs=blobs, fetched_pages=pages)
    specs = registry.specs(
        store=_FakeStore(), conversation_id="g1", conversation_type="group",
        persons=_FakePersons(MILES), deliverer=SinkSender(),
        metrics=metrics or Metrics(), room=_room(), **turn,
    )
    return {spec.name: spec.call for spec in specs}


async def test_unwired_answers_unavailable():
    tools = _tools(search=None)
    out = await tools["web_fetch"](url="https://example.com/a")
    assert out["status"] == "unavailable"


async def test_a_non_http_scheme_is_refused_before_the_provider_is_called():
    fake = _FakeSearchProvider()
    tools = _tools(search=fake)
    out = await tools["web_fetch"](url="file:///etc/passwd")
    assert out["status"] == "nothing_found"
    assert fake.fetch_calls == []


async def test_a_bare_string_with_no_scheme_is_refused():
    fake = _FakeSearchProvider()
    tools = _tools(search=fake)
    out = await tools["web_fetch"](url="example.com/a")
    assert out["status"] == "nothing_found"
    assert fake.fetch_calls == []


async def test_an_identifier_in_the_url_is_refused_before_the_provider_is_called():
    """The egress concern is not SSRF (Tavily connects, never Nora) — it is that
    the URL itself leaves to a THIRD PARTY, model-chosen, and can carry an
    identifier the same way a `web_search` query can."""
    fake = _FakeSearchProvider()
    tools = _tools(search=fake)
    out = await tools["web_fetch"](url="https://example.com/?n=+85212345678")
    assert out["status"] == "nothing_found"
    assert fake.fetch_calls == []


async def test_a_percent_encoded_identifier_in_the_url_is_also_refused():
    fake = _FakeSearchProvider()
    tools = _tools(search=fake)
    out = await tools["web_fetch"](url="https://example.com/?n=%2B85212345678")
    assert out["status"] == "nothing_found"
    assert fake.fetch_calls == []


async def test_a_coordinate_in_the_url_is_refused_before_the_provider_is_called():
    fake = _FakeSearchProvider()
    tools = _tools(search=fake)
    out = await tools["web_fetch"](url="https://example.com/?at=22.31,114.16")
    assert out["status"] == "nothing_found"
    assert fake.fetch_calls == []


async def test_an_ordinary_url_reaches_the_provider():
    fake = _FakeSearchProvider()
    tools = _tools(search=fake)
    out = await tools["web_fetch"](url="https://example.com/a")
    assert out["status"] == "ok"
    assert fake.fetch_calls == ["https://example.com/a"]


async def test_a_raising_provider_degrades_to_unavailable():
    fake = _FakeSearchProvider(raises=True)
    tools = _tools(search=fake)
    out = await tools["web_fetch"](url="https://example.com/a")
    assert out["status"] == "unavailable"


# ---- an Instagram page is instagram_read's ----------------------------------
# A shared post's page link must not be fetched here. The guard is the one
# `media_fetch` has, through the same helper. Every link below is synthetic.

_INSTAGRAM_PAGES = {
    "post": "https://www.instagram.com/p/SynthPost01/",
    "reel": "https://www.instagram.com/reel/SynthReel01/?igsh=c3ludGhldGlj",
    "reels": "https://www.instagram.com/reels/SynthReel01/",
    "story": "https://www.instagram.com/stories/some.account/3000000000000000001/",
    "story_ring": "https://www.instagram.com/stories/some.account/",
    "profile": "https://www.instagram.com/some.account/",
    "bare_host": "https://instagram.com/p/SynthPost01/",
    "http": "http://www.instagram.com/p/SynthPost01/",
    "no_scheme": "instagram.com/p/SynthPost01/",
    "no_scheme_www": "www.instagram.com/reel/SynthReel01/",
}


async def test_an_instagram_page_link_is_routed_to_instagram_read_and_never_fetched():
    """Each page kind, with and without a scheme: `nothing_found`, a note
    naming `instagram_read`, and no call to the provider at all. Positive
    control on the SAME fake: an ordinary page and an Instagram CDN file
    (not a page) still reach it."""
    fake = _FakeSearchProvider()
    tools = _tools(search=fake)
    for kind, url in _INSTAGRAM_PAGES.items():
        out = await tools["web_fetch"](url=url)
        assert out["status"] == "nothing_found", kind
        assert "instagram_read" in out["note"], kind
        assert url not in out["note"], kind
    assert fake.fetch_calls == []

    cdn = "https://scontent.cdninstagram.com/v/t51/synthetic.jpg"
    for url in ("https://example.com/a", cdn):
        assert (await tools["web_fetch"](url=url))["status"] == "ok", url
    assert fake.fetch_calls == ["https://example.com/a", cdn]


async def test_the_guard_holds_with_instagram_off_and_in_a_fire_turn():
    """This harness wires no social backend, so Instagram is OFF here, and
    the guard still answers: it does not depend on `instagram_read` being
    usable. In a fire turn (a reminder, a proactive turn) `instagram_read`
    refuses to open a post nobody asked about; without this guard,
    `web_fetch` would have been the way round that rule."""
    fake = _FakeSearchProvider()
    tools = _tools(search=fake, fire_turn=True)
    out = await tools["web_fetch"](url=_INSTAGRAM_PAGES["post"])

    assert out["status"] == "nothing_found"
    assert fake.fetch_calls == []
    assert (await tools["web_fetch"](url="https://example.com/a"))["status"] == "ok"


async def test_a_mobile_instagram_page_link_asks_for_the_www_link():
    """`m.instagram.com` is a host `instagram_read` refuses, so the note does
    not send her there: it asks for the www link. Nothing is fetched."""
    fake = _FakeSearchProvider()
    tools = _tools(search=fake)
    for url in ("https://m.instagram.com/reel/SynthReel01/", "m.instagram.com/p/SynthPost01/"):
        out = await tools["web_fetch"](url=url)
        assert out["status"] == "nothing_found", url
        assert "www.instagram.com" in out["note"], url
    assert fake.fetch_calls == []


# ---- an X post/profile or LinkedIn person/company link is x_read's/
# linkedin_read's. Every link below is synthetic.

_X_PAGES = {
    "post": "https://x.com/synth_user01/status/9000000000000000001",
    "profile": "https://twitter.com/synth_user02",
    "mobile_post": "https://mobile.x.com/synth_user03/status/9000000000000000003",
    "mobile_profile": "https://mobile.twitter.com/synth_user04",
    "www": "https://www.x.com/synth_user05",
    "no_scheme": "x.com/synth_user01/status/9000000000000000001",
    # An id-only post link (no username segment).
    "id_only_post": "https://x.com/i/web/status/9000000000000000006",
    # Anything after the post id is ignored (a photo index).
    "post_with_photo_segment": "https://x.com/synth_user01/status/9000000000000000001/photo/1",
    # Share junk in the query is dropped, never sent on.
    "post_with_query": "https://x.com/synth_user01/status/9000000000000000001?s=20",
    # `urlsplit().hostname` lowercases the host, so an upper-case paste reads
    # the same as the lower-case spelling.
    "uppercase_host": "https://X.COM/synth_user06",
}


async def test_an_x_link_is_routed_to_x_read_and_never_fetched():
    """Each X shape the parser accepts — a post, a profile, and every
    mobile/alternate host `x_links.X_HOSTS` already reads: `nothing_found`, a
    note naming `x_read`, and no call to the provider. Positive control on
    the SAME fake: X's shortener, X's own CDN, a reserved X page and a
    lookalike host still reach it."""
    fake = _FakeSearchProvider()
    tools = _tools(search=fake)
    for kind, url in _X_PAGES.items():
        out = await tools["web_fetch"](url=url)
        assert out["status"] == "nothing_found", kind
        assert "x_read" in out["note"], kind
        assert url not in out["note"], kind
    assert fake.fetch_calls == []

    still_fetched = (
        "https://t.co/synthShort1",  # a shortener, not X's own page
        "https://pbs.twimg.com/media/synthetic.jpg",  # X's own CDN file
        "https://x.com.evil.example/synth_user01",  # a lookalike host
        "https://x.com/explore",  # a reserved X page, not an account
        "https://example.com/a",
    )
    for url in still_fetched:
        assert (await tools["web_fetch"](url=url))["status"] == "ok", url
    assert fake.fetch_calls == list(still_fetched)


_LINKEDIN_PAGES = {
    "person": "https://www.linkedin.com/in/synth-person-01",
    "company": "https://linkedin.com/company/synth-company-01",
    "country_subdomain": "https://hk.linkedin.com/in/synth-person-02",
    "no_scheme": "linkedin.com/in/synth-person-01",
}


async def test_a_linkedin_person_or_company_link_is_routed_to_linkedin_read():
    fake = _FakeSearchProvider()
    tools = _tools(search=fake)
    for kind, url in _LINKEDIN_PAGES.items():
        out = await tools["web_fetch"](url=url)
        assert out["status"] == "nothing_found", kind
        assert "linkedin_read" in out["note"], kind
        assert url not in out["note"], kind
    assert fake.fetch_calls == []


async def test_a_mobile_linkedin_link_asks_for_the_www_link():
    """`m.linkedin.com` is a host the parser's own charset refuses (a country
    subdomain is exactly two letters, and `m` is one) — the same shape as
    Instagram's mobile host, so the note asks for the www link instead of
    naming `linkedin_read`. Nothing is fetched."""
    fake = _FakeSearchProvider()
    tools = _tools(search=fake)
    for url in (
        "https://m.linkedin.com/in/synth-person-03",
        "m.linkedin.com/company/synth-company-04",
    ):
        out = await tools["web_fetch"](url=url)
        assert out["status"] == "nothing_found", url
        assert "www.linkedin.com" in out["note"], url
    assert fake.fetch_calls == []


async def test_a_linkedin_post_and_other_unclaimed_linkedin_urls_still_fetch():
    """A LinkedIn post is never claimed: `linkedin_read` cannot read one from
    its link, and a public post page is something `web_fetch` may still be
    able to read. Same treatment as `lnkd.in`
    and LinkedIn's own CDN host."""
    fake = _FakeSearchProvider()
    tools = _tools(search=fake)
    still_fetched = (
        "https://www.linkedin.com/posts/synth-person-01_synthetic-activity-9000000000000000001/",
        "https://m.linkedin.com/posts/synth-person-01_synthetic-activity-9000000000000000002/",
        "https://lnkd.in/synthShort2",  # a shortener, not LinkedIn's own page
        "https://media.licdn.com/dms/image/synthetic.jpg",  # LinkedIn's own CDN file
        "https://example.com/a",
    )
    for url in still_fetched:
        assert (await tools["web_fetch"](url=url))["status"] == "ok", url
    assert fake.fetch_calls == list(still_fetched)


# ---- ADR 0015 §3: how to report a status rides in the result ----------------
# `web_search` shares this closure's harness (one `search_source`, both verbs),
# so its notes are pinned here beside `web_fetch`'s.

_DASHES = ("—", "–")


def _assert_noted(case: str, out: dict, status: str) -> None:
    assert out["status"] == status, (case, out)
    assert isinstance(out.get("note"), str) and out["note"].strip(), case
    assert not any(d in out["note"] for d in _DASHES), case


async def test_every_non_ok_web_status_carries_a_note():
    """Every non-ok path of both verbs, the provider's own included, so a path
    that loses its note (the reporting rule for that status) goes red."""
    empty = _tools(search=_FakeSearchProvider(
        search={"status": "nothing_found", "results": []}, fetch={"status": "nothing_found"},
    ))
    raising = _tools(search=_FakeSearchProvider(raises=True))
    unwired = _tools(search=None)
    from nora.infra.search._shared import UNAVAILABLE_FETCH, UNAVAILABLE_SEARCH
    down = _tools(search=_FakeSearchProvider(search=UNAVAILABLE_SEARCH, fetch=UNAVAILABLE_FETCH))
    search_cases = {
        "nothing_found/identifier": (empty, "call +85212345678"),
        "nothing_found/coordinate": (empty, "22.31,114.16"),
        "nothing_found/empty": (empty, "a real question"),
        "unavailable/unwired": (unwired, "a real question"),
        "unavailable/provider": (down, "a real question"),
    }
    for case, (tools, query) in search_cases.items():
        _assert_noted(f"web_search {case}", await tools["web_search"](query=query),
                      case.split("/")[0])
    fetch_cases = {
        "nothing_found/not_a_url": (empty, "example.com/a"),
        "nothing_found/instagram_page": (empty, "https://www.instagram.com/p/SynthPost01/"),
        "nothing_found/instagram_mobile_page": (empty, "https://m.instagram.com/p/SynthPost01/"),
        "nothing_found/x_page": (empty, "https://x.com/synth_user01/status/9000000000000000001"),
        "nothing_found/linkedin_page": (empty, "https://www.linkedin.com/in/synth-person-01"),
        "nothing_found/linkedin_mobile_page": (empty, "https://m.linkedin.com/in/synth-person-03"),
        "nothing_found/identifier": (empty, "https://example.com/?n=%2B85212345678"),
        "nothing_found/coordinate": (empty, "https://example.com/?at=22.31,114.16"),
        "nothing_found/dead": (empty, "https://example.com/a"),
        "unavailable/unwired": (unwired, "https://example.com/a"),
        "unavailable/raised": (raising, "https://example.com/a"),
        "unavailable/provider": (down, "https://example.com/a"),
    }
    for case, (tools, url) in fetch_cases.items():
        _assert_noted(f"web_fetch {case}", await tools["web_fetch"](url=url),
                      case.split("/")[0])


async def test_an_ok_web_note_comes_before_the_page_written_text():
    """The reading rules that left the descriptions (a stranger's words, give
    the link, say which page) ride with the `ok`, placed right after `status`
    so they are read before the text they are about."""
    tools = _tools(search=_FakeSearchProvider(
        search={"status": "ok", "results": [{"url": "https://a.example", "content": "x"}]},
        fetch={"status": "ok", "url": "https://a.example", "text": "the page"},
    ))
    found = await tools["web_search"](query="a real question")
    assert list(found)[:3] == ["status", "note", "results"]
    assert "`url`" in found["note"] and "stranger" in found["note"]
    page = await tools["web_fetch"](url="https://a.example")
    assert list(page)[:2] == ["status", "note"]
    assert "the page" in page["text"] and page["text"].startswith("<fetched_page")
    assert "which page" in page["note"] and "stranger" in page["note"]
    # A page or snippet is partial: absence from it is not proof of absence.
    assert "not proof it doesn't exist" in found["note"]
    assert "not proof it doesn't exist" in page["note"]


async def test_a_file_link_handle_points_at_file_fetch_not_at_the_url():
    # The model is shown `[Google Doc link c41d09]`, never the URL; passing that
    # to web_fetch must not answer "ask them for the actual URL" and give up.
    # Brackets or not, the note names file_fetch and the code.
    fake = _FakeSearchProvider()
    tools = _tools(search=fake)
    for given in (
        "[Google Doc link c41d09]",
        "Google Sheet link C41D09",
        " [google slides link c41d09] ",
    ):
        out = await tools["web_fetch"](url=given)
        assert out["status"] == "nothing_found"
        assert "file_fetch" in out["note"] and "c41d09" in out["note"]
        # A shared picture or video is looked at, not read as text.
        assert "media_fetch" in out["note"]
        assert "actual URL" not in out["note"]
    assert fake.fetch_calls == []


async def test_a_bare_word_is_still_asked_for_its_url():
    out = await _tools(search=_FakeSearchProvider())["web_fetch"](url="c41d09")
    assert "actual URL" in out["note"]


async def test_a_link_built_around_a_handles_code_points_at_its_code():
    # Shown `[Google Drive link 491db6]`, she may send
    # `https://drive.google.com/file/d/491db6` or a folder URL to web_fetch;
    # neither may reach the provider, which would answer "couldn't read that
    # page".
    fake = _FakeSearchProvider()
    tools = _tools(search=fake)
    for given in ("https://drive.google.com/file/d/491db6",
                  "https://drive.google.com/drive/folders/491DB6"):
        out = await tools["web_fetch"](url=given)
        assert out["status"] == "nothing_found"
        assert "491db6" in out["note"] and "computer_import" in out["note"]
    assert fake.fetch_calls == []


async def test_a_second_call_reads_the_stored_page_without_fetching_again():
    fake = _FakeSearchProvider()
    tools = _tools(search=fake, blobs=FakeBlobStore(), pages=_FakePages())
    await tools["web_fetch"](url="https://a.example")
    out = await tools["web_fetch"](url="https://a.example")
    assert fake.fetch_calls == ["https://a.example"]
    assert out["status"] == "ok" and "the page" in out["text"]


async def test_offset_reads_the_next_slice_of_the_same_stored_page():
    long_page = "a paragraph of prose here\n\n" * 400   # ~10k chars, > one slice
    fake = _FakeSearchProvider(
        fetch={"status": "ok", "url": "https://a.example", "text": long_page})
    tools = _tools(search=fake, blobs=FakeBlobStore(), pages=_FakePages())
    first = await tools["web_fetch"](url="https://a.example")
    assert first["total"] == len(long_page)
    assert first["next_offset"] == 3000
    second = await tools["web_fetch"](
        url="https://a.example", offset=first["next_offset"])
    assert second["offset"] == 3000 and "next_offset" in second
    # Both reads answered from ONE materialization.
    assert fake.fetch_calls == ["https://a.example"]


async def test_about_returns_the_matching_parts_verbatim():
    text = ("the intro paragraph says hello\n\n"
            "the evaluation section compares the two arms\n\n"
            "an outro with nothing relevant\n\n"
            "more evaluation detail in the appendix")
    fake = _FakeSearchProvider(
        fetch={"status": "ok", "url": "https://a.example", "text": text})
    tools = _tools(search=fake, blobs=FakeBlobStore(), pages=_FakePages())
    out = await tools["web_fetch"](url="https://a.example", about="evaluation")
    assert out["status"] == "ok" and out["total"] == len(text)
    # A short page is one chunk, so one part, holding the page's own words.
    assert len(out["parts"]) == 1
    assert out["parts"][0].startswith("<fetched_page")
    assert "evaluation section" in out["parts"][0]


async def test_about_ranks_separate_chunks_by_term_hits():
    text = ("filler " * 400 + "\n\n" +
            "the evaluation section compares the two arms\n\n" +
            "filler " * 400)
    fake = _FakeSearchProvider(
        fetch={"status": "ok", "url": "https://a.example", "text": text})
    tools = _tools(search=fake, blobs=FakeBlobStore(), pages=_FakePages())
    out = await tools["web_fetch"](url="https://a.example", about="evaluation")
    assert "evaluation section" in out["parts"][0]


async def test_about_a_missing_topic_answers_nothing_found_with_a_note():
    fake = _FakeSearchProvider(
        fetch={"status": "ok", "url": "https://a.example", "text": "only this"})
    tools = _tools(search=fake, blobs=FakeBlobStore(), pages=_FakePages())
    out = await tools["web_fetch"](url="https://a.example", about="evaluation")
    assert out["status"] == "nothing_found" and out["note"]


async def test_without_a_page_store_the_tool_still_serves_the_fresh_text():
    tools = _tools(search=_FakeSearchProvider())
    out = await tools["web_fetch"](url="https://a.example")
    assert out["status"] == "ok" and "the page" in out["text"]


async def test_an_about_miss_does_not_claim_the_page_lacks_the_topic():
    fake = _FakeSearchProvider(fetch={
        "status": "ok", "url": "https://a.example", "text": "only this",
        "truncated": True})
    tools = _tools(search=fake, blobs=FakeBlobStore(), pages=_FakePages())
    out = await tools["web_fetch"](url="https://a.example", about="evaluation")
    assert out["status"] == "nothing_found" and out["truncated"] is True
    assert "doesn't mention" not in out["note"] and "cut short" in out["note"]


async def test_an_about_with_nothing_to_look_for_says_so():
    tools = _tools(search=_FakeSearchProvider(), blobs=FakeBlobStore(), pages=_FakePages())
    out = await tools["web_fetch"](url="https://a.example", about="a")
    assert out["status"] == "nothing_found" and "two letters" in out["note"]


async def test_a_new_fetch_purges_expired_pages_and_their_unheld_bytes():
    from datetime import UTC, datetime, timedelta

    from nora.domain.fetched_page import FetchedPage
    clock = [0.0]
    blobs, pages = FakeBlobStore(clock=lambda: clock[0]), _FakePages()
    old_key = await blobs.put(data=b"expired text")
    shared_key = await blobs.put(data=b"live text")
    clock[0] = 7200.0  # past the delete's put grace
    past = datetime.now(UTC) - timedelta(days=2)
    pages.rows[("g1", "https://old.example")] = FetchedPage(
        "g1", "https://old.example", old_key, past, past + timedelta(hours=24), {})
    pages.rows[("g1", "https://gone.example")] = FetchedPage(
        "g1", "https://gone.example", shared_key, past, past + timedelta(hours=24), {})
    pages.rows[("g2", "https://live.example")] = FetchedPage(
        "g2", "https://live.example", shared_key, past,
        datetime.now(UTC) + timedelta(hours=1), {})
    tools = _tools(search=_FakeSearchProvider(), blobs=blobs, pages=pages)
    out = await tools["web_fetch"](url="https://a.example")
    assert out["status"] == "ok"
    assert old_key not in blobs.blobs and shared_key in blobs.blobs
    assert ("g1", "https://old.example") not in pages.rows


async def test_a_fetched_page_names_the_backend_that_answered_on_every_read():
    """The page is read once; later reads of the kept copy still name who read it."""
    fake = _FakeSearchProvider(fetch={"status": "ok", "url": "u", "text": "the page"})
    tools = _tools(
        fetch=FetchChain([("firecrawl", fake)]), blobs=FakeBlobStore(), pages=_FakePages(),
    )
    first = await tools["web_fetch"](url="https://example.com/a")
    again = await tools["web_fetch"](url="https://example.com/a", about="page")
    missed = await tools["web_fetch"](url="https://example.com/a", about="absent")
    assert [first["backend"], again["backend"], missed["backend"]] == ["firecrawl"] * 3
    assert fake.fetch_calls == ["https://example.com/a"]


async def test_a_page_a_backend_could_not_read_names_that_backend():
    fake = _FakeSearchProvider(fetch={"status": "nothing_found"})
    tools = _tools(fetch=FetchChain([("firecrawl", fake)]))
    out = await tools["web_fetch"](url="https://example.com/a")
    assert (out["status"], out["backend"]) == ("nothing_found", "firecrawl")
    assert out["note"]


async def test_a_read_that_fell_back_is_counted_by_why():
    down = FirecrawlFetcher(url="http://127.0.0.1:1", timeout_seconds=2.5)
    fake = _FakeSearchProvider(fetch={"status": "ok", "url": "u", "text": "the page"})
    metrics = Metrics()
    tools = _tools(fetch=FetchChain([("firecrawl", down), ("tavily", fake)]), metrics=metrics)
    out = await tools["web_fetch"](url="https://example.com/a")
    assert out["backend"] == "tavily" and "fallback" not in out
    assert metrics.get("nora_web_fetch_fallback_total", reason="unreachable") == 1
