"""`[search]` decides the ordered backends `web_fetch` reads through, and a host config that names
no scraper keeps the backend it had.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest
import tomli_w

from nora.config import ConfigError, load
from nora.media.wire import search as search_wiring

_SCRAPER = {"url": "http://firecrawl-relay:3002"}


def _wiring(path: Path, monkeypatch, search: dict, *, tavily_key: bool = True):
    monkeypatch.setenv("OMNIROUTE_API_KEY", "test-key")
    monkeypatch.setenv("EXA_API_KEY", "exa-key")
    if tavily_key:
        monkeypatch.setenv("TAVILY_API_KEY", "tavily-key")
    else:
        monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    raw = tomllib.loads(path.read_text())
    raw["search"] = {"enabled": True, **search}
    path.write_text(tomli_w.dumps(raw))
    return search_wiring(load(path))


def _names(chain) -> list[str]:
    return [name for name, _backend in chain.backends]


@pytest.mark.parametrize(
    ("search", "order"),
    [
        # No scraper configured: the backend each of these had before.
        ({"provider": "tavily"}, ["tavily"]),
        ({"provider": "exa"}, ["exa"]),
        ({"provider": "tavily", "fetch_provider": "exa"}, ["exa"]),
        ({"provider": "exa", "fetch_provider": "tavily"}, ["tavily"]),
        # A scraper configured: first by default, and a single name still means that one.
        ({"provider": "tavily", "firecrawl": _SCRAPER}, ["firecrawl", "tavily"]),
        ({"provider": "tavily", "fetch_provider": "exa", "firecrawl": _SCRAPER}, ["exa"]),
        ({"fetch_provider": ["exa", "firecrawl"], "firecrawl": _SCRAPER}, ["exa", "firecrawl"]),
        # Named with no url: not configured, so it is left out.
        ({"fetch_provider": ["firecrawl", "exa"]}, ["exa"]),
    ],
)
def test_the_config_gives_the_fetch_order(example_config_path, monkeypatch, search, order):
    wiring = _wiring(example_config_path, monkeypatch, search)
    assert _names(wiring.fetch_client) == order


def test_a_scraper_reads_pages_when_the_search_key_is_unset(example_config_path, monkeypatch):
    wiring = _wiring(
        example_config_path, monkeypatch, {"firecrawl": _SCRAPER}, tavily_key=False,
    )
    assert _names(wiring.fetch_client) == ["firecrawl"]
    assert wiring.search_client is None


def test_a_watched_page_is_read_by_the_first_backend_only(example_config_path, monkeypatch):
    wiring = _wiring(example_config_path, monkeypatch, {"firecrawl": _SCRAPER})
    assert _names(wiring.watch_client) == ["firecrawl"]


@pytest.mark.parametrize("value", [[], ["tavily", "tavily"], ["bing"], "bing"])
def test_a_malformed_fetch_order_stops_the_process(example_config_path, monkeypatch, value):
    with pytest.raises(ConfigError, match="fetch_provider"):
        _wiring(example_config_path, monkeypatch, {"fetch_provider": value})


@pytest.mark.parametrize(
    "url",
    [
        "https://api.firecrawl.dev",
        "https://firecrawl.dev/v2",
        "http://firecrawl.example.com:3002",
        "http://8.8.8.8:3002",
        "http://169.254.169.254",
        "firecrawl-relay:3002",
        "http://key@firecrawl-relay:3002",
        # 8.8.8.8 and its neighbours written as one number, in hex, in octal and short.
        "http://134744072:3002",
        "http://0x08080808:3002",
        "http://01002004010:3002",
        "http://0x8.0x8.0x8.0x8",
        "http://010.010.010.010",
        "http://8.8.2056",
        "http://[::ffff:8.8.8.8]:3002",
        "http://[2002:808:808::1]:3002",
    ],
)
def test_a_scraper_that_is_not_noras_own_stops_the_process(
    example_config_path, monkeypatch, url,
):
    with pytest.raises(ConfigError, match="Nora's own scraper"):
        _wiring(example_config_path, monkeypatch, {"firecrawl": {"url": url}})


@pytest.mark.parametrize(
    "url", [
        "http://firecrawl-relay:3002", "http://127.0.0.1:3002", "http://172.20.0.5:3002",
        "http://[::1]:3002",
    ],
)
def test_a_service_name_or_private_address_is_accepted(example_config_path, monkeypatch, url):
    wiring = _wiring(example_config_path, monkeypatch, {"firecrawl": {"url": url}})
    assert _names(wiring.fetch_client) == ["firecrawl", "tavily"]
