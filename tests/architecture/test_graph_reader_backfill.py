"""The backfill exemption admits only its listed sites, each as reviewed."""

import json
from pathlib import Path

import pytest

from tests.architecture.graph_reader_backfill import (
    BACKFILL_SITES,
    require_reviewed_read,
    reviewed_discoveries,
)
from tests.architecture.graph_reader_scan import Site

_ROOT = Path(__file__).resolve().parents[2]
_PINS = Path(__file__).with_name("graph_query_reader_allowlist.json")
_SITE = Site("nora.subject.backfill", "first_message", "32e7a6f30137f57bd928")


def _load(module: str) -> str | None:
    path = _ROOT / (module.replace(".", "/") + ".py")
    return path.read_text() if path.is_file() else None


def _entry(site: Site) -> dict:
    return next(e for e in json.loads(_PINS.read_text())
                if Site(e["module"], e["symbol"], e["fingerprint"]) == site)


def test_an_edited_backfill_function_must_be_reviewed_again():
    source = _load(_SITE.module) or ""
    edited = source.replace("MESSAGES.c.unit == unit))", "MESSAGES.c.unit == unit).limit(1))")
    assert edited != source
    require_reviewed_read(_SITE, _entry(_SITE), _load)
    with pytest.raises(AssertionError):
        require_reviewed_read(_SITE, _entry(_SITE), lambda m: edited if m == _SITE.module
                              else _load(m))


def test_an_unlisted_backfill_read_is_not_admitted():
    unlisted = Site("nora.subject.backfill", "first_input", "0" * 20)
    assert unlisted not in BACKFILL_SITES
    rows = {unlisted: {"count": 1, "guard": "excused", "excuse": "backfill-bookkeeping",
                       "owner": "", "proof": "x"}}
    assert reviewed_discoveries(rows, {}, _load) == {}
