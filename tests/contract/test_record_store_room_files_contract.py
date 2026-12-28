"""Shared SQL and fake `RecordStore` behavior: whose files and links a room's reads give."""

# ruff: noqa: F811 - pytest resolves the imported fixture names.
from __future__ import annotations

import dataclasses

from nora.domain.external_files import ExternalFileRef
from tests.contract.test_record_store_contract import (  # noqa: F401 - fixtures used by name
    G1,
    _record_db,
    _with_media,
    store,
)


async def test_the_media_and_links_of_a_room_are_not_those_of_its_namesake_elsewhere(store):
    """Two platforms may give a room the same id; one room never holds the other's files."""
    link = ExternalFileRef("google_drive", "fixture-file", "u1", label="Google Doc link")
    for platform, ts in (("signal", 10), ("telegram", 20)):
        await store.append(message=dataclasses.replace(
            _with_media(ts=ts, sha=f"{ts:064x}"), platform=platform, external_files=(link,)))
    for read in (store.media_rows, store.external_file_rows):
        assert [r.ts for r in await read(**G1, since_ts=0, limit=9)] == [10]
        assert [r.ts for r in await read(**{**G1, "platform": "telegram"},
                                         since_ts=0, limit=9)] == [20]
