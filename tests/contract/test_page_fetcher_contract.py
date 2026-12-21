"""Every page fetch backend answers in one shape and wording, and the ordered chain asks the next
one only when a backend cannot answer.

The hosted vendors' fake is the search contract's; `_Firecrawl` answers the statuses and envelopes
a self-hosted Firecrawl was observed to return behind the egress gateway.
"""

from __future__ import annotations

import asyncio

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from nora.domain.ports import PageFetcher
from nora.infra.search import (
    ExaSearchProvider,
    FetchChain,
    FirecrawlFetcher,
    TavilySearchProvider,
)
from tests.contract.test_search_provider_contract import (
    _IMAGES,
    _IMAGES_RAW,
    _PAGE,
    _URL,
    _Vendors,
)

_DEAD = "http://127.0.0.1:1"
# An address no other backend may learn, since it names a person.
_PRIVATE = "https://refused.example/Alice/home?note=private-plan"
# Situations where the destination was refused or not reached: what the chain answers over HTTP
# (a page status from the scraper) and over HTTPS (only that every engine failed).
_REFUSALS = ["gateway_refused", "private_literal", "proxy_down", "engines_failed", "bad_address"]
# Situations where the scraper reached an answer about the page: (status, the chain's status).
_PAGE_ANSWERS = [
    ("missing", "nothing_found"),
    ("forbidden", "nothing_found"),
    ("empty", "nothing_found"),
    ("gateway_refused", "nothing_found"),
    ("private_literal", "nothing_found"),
    ("page_error", "unavailable"),
    ("proxy_down", "unavailable"),
    ("engines_failed", "unavailable"),
    ("bad_address", "unavailable"),
]
# Situations where the scraper itself could not answer: (situation, the reason counted).
_BACKEND_FAILURES = [
    ("api_error", "error"),
    ("rate_limited", "error"),
    ("scrape_timeout", "timeout"),
    ("notjson", "error"),
    ("no_metadata", "error"),
    ("hang", "timeout"),
]
_SCRAPER_ERRORS = {
    "bad_address": (400, "BAD_REQUEST"),
    "engines_failed": (500, "SCRAPE_ALL_ENGINES_FAILED"),
    "api_error": (500, "UNKNOWN_ERROR"),
    "scrape_timeout": (408, "SCRAPE_TIMEOUT"),
    "rate_limited": (429, None),
}


class _Firecrawl:
    """`/v2/scrape`. `mode` is the situation."""

    def __init__(self) -> None:
        self.mode = "ok"
        self.requests: list[dict] = []
        self.release = asyncio.Event()

    @staticmethod
    def _page(status: int, markdown: str) -> web.Response:
        return web.json_response({"success": True, "data": {
            "markdown": markdown, "images": _IMAGES_RAW,
            "metadata": {"statusCode": status},
        }})

    async def scrape(self, request: web.Request) -> web.Response:
        self.requests.append(await request.json())
        if self.mode == "private_literal":
            return web.json_response({
                "success": False, "code": "BAD_REQUEST",
                "error": "URL targets a private, loopback, or reserved address",
            }, status=400)
        if self.mode in _SCRAPER_ERRORS:
            status, code = _SCRAPER_ERRORS[self.mode]
            return web.json_response({"success": False, "code": code}, status=status)
        if self.mode == "notjson":
            return web.Response(text="<html>gateway</html>", content_type="text/html")
        if self.mode == "no_metadata":
            return web.json_response({"success": True, "data": {"markdown": _PAGE}})
        if self.mode == "hang":
            await self.release.wait()
        status, markdown = {
            "missing": (404, "Not Found"),
            "forbidden": (403, ""),
            "empty": (200, "  \n"),
            "gateway_refused": (597, "Invalid upstream proxy credentials"),
            "page_error": (500, "boom"),
            "proxy_down": (599, "Upstream Error"),
        }.get(self.mode, (200, _PAGE))
        return self._page(status, markdown)


class _CountingVendors(_Vendors):
    def __init__(self) -> None:
        super().__init__()
        self.fetches = 0
        self.asked: list[object] = []

    async def tavily_extract(self, request: web.Request) -> web.Response:
        self.fetches += 1
        self.asked.append(await request.json())
        return await super().tavily_extract(request)


@pytest.fixture
async def backends():
    """Both fakes on one server, with the builders that point a real adapter at them."""
    firecrawl, vendors = _Firecrawl(), _CountingVendors()
    app = web.Application()
    app.router.add_post("/firecrawl/v2/scrape", firecrawl.scrape)
    app.router.add_post("/tavily/extract", vendors.tavily_extract)
    app.router.add_post("/exa/contents", vendors.exa_contents)
    server = TestServer(app)
    await server.start_server()
    base = str(server.make_url("")).rstrip("/")

    def build(name: str, *, host: str = base) -> PageFetcher:
        if name == "firecrawl":
            return FirecrawlFetcher(url=f"{host}/firecrawl", timeout_seconds=2.5)
        if name == "tavily":
            return TavilySearchProvider(api_key="k", extract_url=f"{host}/tavily/extract")
        return ExaSearchProvider(api_key="k", contents_url=f"{host}/exa/contents")

    yield firecrawl, vendors, build
    firecrawl.release.set()
    await server.close()


def _chain(build, *names: str) -> FetchChain:
    return FetchChain([(name, build(name)) for name in names])


# ---- one shape across backends ----------------------------------------------


@pytest.mark.parametrize("name", ["tavily", "exa", "firecrawl"])
async def test_every_backend_returns_the_same_ok_shape(backends, name):
    _firecrawl, _vendors, build = backends
    impl = build(name)
    assert isinstance(impl, PageFetcher)
    out = await impl.fetch(url=_URL)
    assert out == {
        "status": "ok", "url": _URL, "text": _PAGE[:3000], "truncated": True, "images": _IMAGES,
    }


@pytest.mark.parametrize("name", ["tavily", "exa", "firecrawl"])
async def test_every_backend_reports_a_dead_host_as_unavailable_in_one_wording(backends, name):
    _firecrawl, _vendors, build = backends
    out = await build(name, host=_DEAD).fetch(url=_URL)
    assert out["status"] == "unavailable"
    assert "don't answer as if you'd read it" in out["note"]


async def test_firecrawl_gives_the_scrape_less_time_than_the_client_waits(backends):
    firecrawl, _vendors, build = backends
    await build("firecrawl").fetch(url=_URL)
    assert firecrawl.requests[0]["url"] == _URL
    assert firecrawl.requests[0]["timeout"] == 500   # 2.5 s less the 2 s margin


# ---- the order --------------------------------------------------------------


async def test_the_first_backend_that_answers_is_named_and_the_next_is_not_asked(backends):
    _firecrawl, vendors, build = backends
    out = await _chain(build, "firecrawl", "tavily").fetch(url=_URL)
    assert (out["status"], out["backend"]) == ("ok", "firecrawl")
    assert vendors.fetches == 0 and "fallback" not in out


@pytest.mark.parametrize(("mode", "status"), _PAGE_ANSWERS)
async def test_an_answer_about_the_page_is_never_asked_again_elsewhere(backends, mode, status):
    firecrawl, vendors, build = backends
    firecrawl.mode = mode
    out = await _chain(build, "firecrawl", "tavily").fetch(url=_URL)
    assert (out["status"], out["backend"]) == (status, "firecrawl")
    assert vendors.fetches == 0
    assert "final" not in out
    assert "Upstream" not in str(out) and "proxy" not in str(out)


@pytest.mark.parametrize("mode", _REFUSALS)
async def test_a_refused_address_naming_a_person_never_reaches_a_hosted_backend(backends, mode):
    firecrawl, vendors, build = backends
    firecrawl.mode = mode
    out = await _chain(build, "firecrawl", "tavily").fetch(url=_PRIVATE)
    assert vendors.asked == []
    assert (out["backend"], out["status"] in ("nothing_found", "unavailable")) == (
        "firecrawl", True,
    )
    assert "reason" not in out and "fallback" not in out


@pytest.mark.parametrize(("mode", "reason"), _BACKEND_FAILURES)
async def test_a_backend_that_cannot_answer_hands_on_to_the_next(backends, mode, reason):
    firecrawl, vendors, build = backends
    firecrawl.mode = mode
    out = await _chain(build, "firecrawl", "tavily").fetch(url=_URL)
    assert (out["status"], out["backend"], out["fallback"]) == ("ok", "tavily", reason)
    assert vendors.fetches == 1


async def test_a_refused_connection_hands_on_to_the_next(backends):
    _firecrawl, vendors, build = backends
    chain = FetchChain([("firecrawl", build("firecrawl", host=_DEAD)), ("tavily", build("tavily"))])
    out = await chain.fetch(url=_URL)
    assert (out["status"], out["backend"], out["fallback"]) == ("ok", "tavily", "unreachable")
    assert vendors.fetches == 1


async def test_when_no_backend_answers_the_result_is_unavailable_and_names_none(backends):
    _firecrawl, _vendors, build = backends
    chain = FetchChain([
        ("firecrawl", build("firecrawl", host=_DEAD)), ("tavily", build("tavily", host=_DEAD)),
    ])
    out = await chain.fetch(url=_URL)
    assert out["status"] == "unavailable"
    assert "backend" not in out


async def test_the_primary_alone_never_substitutes_another_backends_text(backends):
    """A page watch compares read to read: an outage must be `unavailable`, not a new text."""
    _firecrawl, vendors, build = backends
    chain = FetchChain([("firecrawl", build("firecrawl", host=_DEAD)), ("tavily", build("tavily"))])
    out = await chain.first().fetch(url=_URL)
    assert out["status"] == "unavailable"
    assert vendors.fetches == 0
