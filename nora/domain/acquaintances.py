"""What was held of somebody before they joined, and which readers it is closed to
(docs/design/principles.md, 13). It decides nothing alone: Clearance and the member rule ask it."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

__all__ = ["SAME_PERSON", "AcquaintanceLink", "Before", "closed_to"]

#: The attribute of the fact that is an acquaintance link: it is about both, who they are said to be
#: and who they were known as. No writer is offered the word yet.
SAME_PERSON = "same_person"


@dataclass(frozen=True, slots=True)
class AcquaintanceLink:
    """Nora's belief that one acquaintance is somebody with an account, and what tells of them."""

    #: The id that the lineage entry of whatever tells something of them names.
    acquaintance: str
    persons: frozenset[str] = frozenset()
    #: `(platform, account id)` of accounts that nobody registered yet.
    accounts: frozenset[tuple[str, str]] = field(default=frozenset(), repr=False)
    #: Graph ids of the notes that tell of them, of the messages those cite and of what holds one.
    records: frozenset[str] = frozenset()
    #: The same messages by their ids in the conversation record.
    messages: frozenset[int] = frozenset()


@dataclass(frozen=True, slots=True)
class Before:
    """What is closed to given readers, for it was held of one of them before they joined."""

    acquaintances: frozenset[str] = frozenset()
    records: frozenset[str] = frozenset()
    messages: frozenset[int] = frozenset()
    #: The links could not be read: whatever tells of an acquaintance may be of a reader.
    unread: bool = False

    def permits(self, told_of: Iterable[str | None], record: str | None = None) -> bool:
        """Whether the readers may be shown `record`, which tells something of `told_of`."""
        if record is not None and record in self.records:
            return False
        return all(who is not None and not self.unread and who not in self.acquaintances
                   for who in told_of)


def closed_to(
    links: tuple[AcquaintanceLink, ...] | None, people: frozenset[str] | None, *,
    accounts: frozenset[tuple[str, str]] = frozenset(), untold: bool = False,
    canonical: Callable[[str], str] = lambda person: person,
) -> Before:
    """What is closed to `people`, or to everybody Nora knows for None, and to whoever else is
    there: `accounts` that nobody registered, or `untold`, somebody whose account was not told."""
    if links is None:
        return Before(unread=True)
    closed = [
        link for link in links
        if (link.persons and (people is None or people & set(map(canonical, link.persons))))
        or (link.accounts and (untold or link.accounts & accounts))
    ]
    return Before(
        frozenset(link.acquaintance for link in closed),
        frozenset[str]().union(*(link.records for link in closed)),
        frozenset[int]().union(*(link.messages for link in closed)),
    )
