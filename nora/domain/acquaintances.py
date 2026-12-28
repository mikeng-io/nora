"""What was held of somebody before they joined, and which readers it is closed to
(docs/design/principles.md, 13). It decides nothing alone: Clearance and the member rule ask it."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

__all__ = ["LINES", "SAME_PERSON", "AcquaintanceLink", "Before", "LinksNotRead", "LinksUnreadError",
           "closed_to"]

#: The attribute of the fact that is an acquaintance link: it is about both, who they are said to be
#: and who they were known as. The reflection loop alone is offered the word.
SAME_PERSON = "same_person"

#: The tables of what was said in a room. A line names no acquaintance: only the links tell which
#: of them a closed note cites.
LINES = frozenset({"messages", "message_edit", "media_item", "graph_exchange"})


class LinksUnreadError(LookupError):
    """Nobody could say which lines are closed to whoever is there."""


@dataclass(frozen=True, slots=True)
class LinksNotRead:
    """A look at the links of a unit that failed. None is where nothing here can look at all, for
    it opened no graph: nothing it holds was ever weighed against a line."""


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
    #: The links are not known: whatever tells of an acquaintance may be of a reader.
    unread: bool = False
    #: A look at them failed, so that any line may be one that a closed note cites.
    lines_unread: bool = False

    def closed_lines(self) -> frozenset[int]:
        """The ids in the conversation record of what the readers may not be shown."""
        if self.unread:
            raise LinksUnreadError
        return self.messages

    def permits(
        self, told_of: Iterable[str | None], record: str | None = None, source: str = "",
    ) -> bool:
        """Whether the readers may be shown `record` of the table `source`, which tells something
        of `told_of`."""
        if record is not None and record in self.records:
            return False
        if self.lines_unread and source in LINES:
            return False
        return all(who is not None and not self.unread and who not in self.acquaintances
                   for who in told_of)

    def closes_more_than(self, other: Before) -> bool:
        """Whether something is closed by this that was not by `other`."""
        return ((self.unread and not other.unread)
                or (self.lines_unread and not other.lines_unread)
                or not self.acquaintances <= other.acquaintances
                or not self.records <= other.records)


def closed_to(
    links: tuple[AcquaintanceLink, ...] | LinksNotRead | None, people: frozenset[str] | None, *,
    accounts: frozenset[tuple[str, str]] = frozenset(), untold: bool = False,
    canonical: Callable[[str], str] = lambda person: person,
) -> Before:
    """What is closed to `people`, or to everybody Nora knows for None, and to whoever else is
    there: `accounts` that nobody registered, or `untold`, somebody whose account was not told."""
    if links is None or isinstance(links, LinksNotRead):
        return Before(unread=True, lines_unread=links is not None)
    if people is not None:
        people = frozenset(map(canonical, people))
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
