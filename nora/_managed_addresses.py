"""The addresses people are reached at under managed identity, each question in one read."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection

from nora.domain.lineage import PORTAL
from nora.domain.managed import PersonLifecycle
from nora.domain.managed_ports import BindingStore
from nora.persons import direct_account_target

#: A person's ids, the canonical one first, and each `(platform, value)` they present.
Presented = tuple[tuple[str, ...], frozenset[tuple[str, str]]]


async def direct_on(
    bindings: BindingStore, platforms: Collection[str],
) -> dict[str, frozenset[str]]:
    """The direct-message addresses on each platform. Only active people's accounts count: a
    suspended person's address is no sendable target."""
    found: defaultdict[str, set[str]] = defaultdict(set)
    for account in await bindings.accounts_on(*platforms):
        if (target := direct_account_target(account)) is not None:
            found[account.platform].add(target.conversation_id)
    return {platform: frozenset(found[platform]) for platform in platforms}


async def presented_by(
    bindings: BindingStore, person_id: str,
) -> Presented | None:
    """A person's canonical id and former ones, and every `(platform, value)` they present. On the
    portal an address is a person id, and only an active person has one."""
    standing = (await bindings.standings_of((person_id,))).get(person_id)
    if standing is None:
        return None
    person = standing.person
    held = (await bindings.identifiers_of((person.person_id,))).get(person.person_id, ())
    portal = {(PORTAL, person.person_id)} if person.lifecycle is PersonLifecycle.ACTIVE else set()
    return standing.identity_ids, frozenset(pair for pair in held if pair[0] != PORTAL) | portal
