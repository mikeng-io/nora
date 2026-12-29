"""In-memory doubles for social provider and subject index ports."""

from __future__ import annotations

from typing import Any

from nora.domain.ports import (
    UsernameLookup,
)
from nora.testing.blobs import FakeBlobStore as FakeBlobStore
from nora.testing.documents import FakeDocumentStore as FakeDocumentStore


class FakeSocialProvider:
    """Reserve nothing_found for served pairs. Unrouted pairs and outages are unavailable because no
    lookup could establish absence. Ordered calls expose routing and unintended failover."""

    def __init__(
        self,
        answers: dict[tuple[str, str], dict[str, Any]] | None = None,
        *,
        serves: frozenset[tuple[str, str]] | None = None,
        unavailable: bool = False,
    ) -> None:
        self.answers = dict(answers or {})
        # Defaults to whatever it has an answer for, so the common case needs
        # one argument; pass `serves` explicitly to model a backend that
        # legitimately has nothing to return for a verb it does serve.
        self.serves = serves if serves is not None else frozenset(self.answers)
        self.unavailable = unavailable
        self.calls: list[tuple[str, str, str, int]] = []

    async def read(self, *, platform: str, what: str, target: str, limit: int) -> dict[str, Any]:
        self.calls.append((platform, what, target, limit))
        if self.unavailable or (platform, what) not in self.serves:
            return {
                "status": "unavailable",
                "note": "I couldn't read that just now. Say so — don't answer "
                        "as if you'd checked.",
            }
        answer = self.answers.get((platform, what))
        if answer is None:
            return {"status": "nothing_found"}
        return dict(answer)


class FakeSocialSubjectIndex:
    """Return an empty set for unknown people and all IDs for ambiguity. Never guess a handle or
    risk reading someone else's stories. Separate reach refusals from outages, fail closed and
    record asks to verify refusal before network access."""

    def __init__(
        self,
        igids: dict[str, str | frozenset[str]] | None = None,
        *,
        out_of_reach: frozenset[str] = frozenset(),
        unavailable: bool = False,
        social_off: frozenset[str] = frozenset(),
        units: dict[str, frozenset[str]] | None = None,
    ) -> None:
        self.social_off, self.units = social_off, units or {}
        # One igid or several per person, normalised to sets.
        self.igids: dict[str, frozenset[str]] = {
            pid: frozenset({held}) if isinstance(held, str) else frozenset(held)
            for pid, held in (igids or {}).items()
        }
        self.out_of_reach = out_of_reach
        self.unavailable = unavailable
        self.asked: list[str] = []

    async def igids_for(self, *, person_id: str) -> frozenset[str] | None:
        self.asked.append(person_id)
        if self.unavailable:
            return None
        return self.igids.get(person_id, frozenset())

    async def is_tier_zero(self, *, person_id: str) -> bool:
        if self.unavailable:
            return False
        return person_id in self.igids and person_id not in self.out_of_reach

    async def listed_in_unit(self, *, person_id: str, unit: str) -> bool:
        return not self.unavailable and person_id in self.units.get(unit, frozenset())

    async def person_for_igid(self, *, igid: str) -> str | None:
        if self.unavailable:
            return None
        return next((pid for pid, held in self.igids.items() if igid in held), None)

    async def members(self) -> frozenset[str] | None:
        """Every person `is_tier_zero` answers True for, less `social_off`."""
        if self.unavailable:
            return None
        return frozenset(self.igids) - self.out_of_reach - self.social_off


class FakeInstagramAccountLookup:
    """Match exactly under ASCII case folding after ignoring one leading @. Distinguish absence from
    bridge failure and record lookups to prove refusals happen first."""

    def __init__(
        self, accounts: dict[str, str] | None = None, *, unavailable: bool = False,
    ) -> None:
        self.accounts = {name.lower(): igid for name, igid in (accounts or {}).items()}
        self.unavailable = unavailable
        self.asked: list[str] = []

    async def igid_for_username(self, *, username: str) -> UsernameLookup:
        self.asked.append(username)
        if self.unavailable:
            return UsernameLookup("unavailable")
        igid = self.accounts.get(username.strip().removeprefix("@").lower())
        return UsernameLookup("found", igid) if igid else UsernameLookup("none")
