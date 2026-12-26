"""The services on the wake-to-first-speech path, and those a page waits for, stay in memory.

`memswap_limit` is 1 MB above `mem_limit`. Equal limits mean no swap only until systemd
reloads, because Docker does not tell it about a zero (comments on `nora` and `stt`).
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

COMPOSE = Path(__file__).resolve().parents[2] / "docker-compose.yml"

#: The two services whose first call after an idle stretch is on the
#: wake-to-speech path and holds a loaded model. `voice-sidecar` is not here:
#: it streams audio continuously, so it is never idle long enough to page out.
NO_SWAP_SERVICES = ("stt", "voice-wake")

_UNITS = {"b": 1, "k": 1024, "m": 1024**2, "g": 1024**3}


def _bytes(value: object) -> int:
    text = str(value).strip().lower().removesuffix("b")
    if text[-1:] in _UNITS and text[-1:].isalpha():
        return int(float(text[:-1]) * _UNITS[text[-1]])
    return int(text)


def _service(name: str) -> dict:
    return yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["services"][name]


def test_the_services_are_found_so_the_checks_below_can_fail():
    """A positive control: the parse reaches both services."""
    for name in NO_SWAP_SERVICES:
        assert _service(name).get("container_name") == name


def _limited(name: str) -> dict:
    parsed = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    parts = [part["services"] for key, part in parsed.items()
             if key.startswith("x-") and isinstance(part, dict) and "services" in part]
    found = [part[name] for part in (*parts, parsed["services"]) if name in part]
    return max(found, key=len)  # an overlay may name a service again for one more setting


#: What a page of the web app waits for, and the collector it shows.
PAGE_PATH = ("nora", "public-door", "db", "presence", "redis", "kratos", "keto", "hydra")

#: They read or look at what people send, with a model in memory.
MODELS = ("embedder", "face-recogniser")


@pytest.mark.parametrize("name", NO_SWAP_SERVICES + PAGE_PATH + MODELS)
def test_a_service_somebody_waits_for_has_a_memory_limit_and_no_swap_beyond_it(name: str):
    service = _limited(name)
    assert "mem_limit" in service, f"{name} has no mem_limit"
    assert "memswap_limit" in service, f"{name} may swap: no memswap_limit"
    swap = _bytes(service["memswap_limit"]) - _bytes(service["mem_limit"])
    # The deploy script on the server refuses any swap for `stt` until this release's is there.
    assert swap == (0 if name == "stt" else 1024**2), (
        f"{name}: 1 MB of swap; none is lost at a reload, more is used")


def test_what_a_first_page_reads_is_taken_last():
    """memory.low: the database's files and the services a page asks before it shows anything."""
    kept = {name: _bytes(_limited(name)["mem_reservation"]) // 1024**2 for name in (
        "nora", "public-door", "db", "redis", "kratos", "keto", "hydra")}
    assert kept["db"] == 2048
    # `system.slice` on the server holds the same total; more than that is protected by nobody.
    assert sum(kept.values()) == 3200, kept


def test_the_database_keeps_what_is_asked_for_often_in_its_own_cache():
    """The kernel takes the files beside it whatever is reserved; with no swap it cannot take this.
    Half of the limit is left for sorting, connections and the files of the moment."""
    settings = [arg for arg in _limited("db")["command"] if "shared_buffers" in arg]
    assert settings == ["-cshared_buffers=2GB"]
    assert _bytes(_limited("db")["mem_limit"]) >= 2 * 2 * 1024**3


def test_the_stt_limit_leaves_room_for_both_engines():
    """sensevoice (~3.2GB) plus the lazily loaded noise-detection whisper
    (~3.5GB) must fit, or the limit trades slowness for an OOM kill."""
    assert _bytes(_service("stt")["mem_limit"]) >= 7 * 1024**3
