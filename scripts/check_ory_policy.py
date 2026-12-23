"""Check an installed permission model against the access contract, on a disposable local Keto.

Runs every conformance case through `KetoGrantStore`. It replaces all the store holds, so it
refuses a store that is not empty; it never provisions a service or uses live identities.
"""

from __future__ import annotations

import argparse
import asyncio
from urllib.parse import urlsplit

import aiohttp

from nora.domain.access_contract import expand
from nora.domain.managed import OutcomeStatus
from nora.infra.ory import KetoClient
from nora.people import KetoGrantStore
from nora.testing.access_conformance import VERDICT_CASES, RegistryDescription


async def check_policy(read_url: str, write_url: str) -> int:
    for url in (read_url, write_url):
        if urlsplit(url).scheme != "http" or urlsplit(url).hostname not in {
            "127.0.0.1", "localhost", "::1",
        }:
            raise ValueError("the contract check requires a disposable local Keto")
    async with aiohttp.ClientSession() as session:
        client = KetoClient(session, read_url, write_url)
        if await client.all_tuples() != frozenset():
            raise ValueError("the contract check requires an empty Keto")
        store = KetoGrantStore(client)
        try:
            for case in VERDICT_CASES:
                statements = expand(case.listings, case.registry).statements | set(case.statements)
                outcome = await store.rebuild(case.registry, statements)
                if outcome.status is not OutcomeStatus.COMPLETE:
                    raise AssertionError((case.name, outcome))
                answer, = await store.ask((case.question,), case.registry)
                if answer.verdict.value != case.expected.value:
                    raise AssertionError((case.name, case.expected, answer))
        finally:
            await store.rebuild(RegistryDescription(()), ())
            left = await client.all_tuples()  # the stamp of that last write, so it goes too
            if isinstance(left, frozenset) and left:
                await client.patch_tuples(deletes=tuple(left))
    return len(VERDICT_CASES)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--read-url", required=True)
    parser.add_argument("--write-url", required=True)
    args = parser.parse_args()
    print(f"{asyncio.run(check_policy(args.read_url, args.write_url))} permission checks passed")
