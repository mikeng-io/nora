"""identity.toml → reverse index (spec C.6, D.2).
Startup-only; no hot reload."""

from __future__ import annotations

import re
import tomllib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

from pydantic import ValidationError

from .domain.identity import (
    ACCOUNT_LABEL_KEY,
    BoundAccount,
    Identifier,
    metadata_keys,
)
from .domain.models import ConversationTarget, NormalizedMessage, PersonRef, TranscriptRow
from .persons_file import PLATFORM_FIELDS, _PersonsFile


class PersonsError(Exception):
    """A person mapping problem that must stop the process at startup."""


@dataclass(frozen=True)
class Life360Membership:
    """A person's Life360 account as the presence collector needs it: the `member_id` (the
    matchable id)
    and the `circle_id` it belongs to (metadata, optional at parse — a life360 block with no
    circle_id is valid identity but uncollectable, and presence composition refuses to start on
    one).
    This is what lets circle membership live in identity.toml, not the tracked config."""

    person_id: str
    member_id: str
    circle_id: str | None


def sanitize_unmapped(sender_id: str) -> str:
    """'+85212345678' → '852…678'. Never used as a person id — display only."""
    digits = sender_id.lstrip("+")
    if len(digits) <= 6:
        return sender_id.lstrip("+") or sender_id
    return f"{digits[:3]}…{digits[-3:]}"


_UUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_E164 = re.compile(r"^\+\d{6,15}$")
_DIGITS = re.compile(r"^\d{6,20}$")

#: The platforms a direct message can be addressed on. Anything else has no
#: direct address, so `direct_target` answers None for it.
DIRECT_PLATFORMS = ("signal", "whatsapp")


def _direct_address(platform: str, id_value: str) -> str | None:
    """The address a direct message to this one `identity.toml` id goes to, or None when the id is
    not one
    the platform takes as a recipient.
    Signal: an ACI or an E.164 number, as written (signal-cli's `recipient` takes either); a
    username is not a recipient without its `u:` prefix, so it has none."""
    if platform == "signal":
        return id_value if _UUID.match(id_value) or _E164.match(id_value) else None
    if platform == "whatsapp":
        if _E164.match(id_value):
            return f"{id_value[1:]}@s.whatsapp.net"
        if _DIGITS.match(id_value):
            return f"{id_value}@lid"
    return None


def _target_from_ids(platform: str, values: Iterable[str]) -> ConversationTarget | None:
    ids = sorted(values)
    if platform == "signal":
        ranked = [i for i in ids if _UUID.match(i)] + [i for i in ids if _E164.match(i)]
    else:
        ranked = [i for i in ids if _E164.match(i)] + [i for i in ids if _DIGITS.match(i)]
    for value in ranked:
        if address := _direct_address(platform, value):
            return ConversationTarget(platform=platform, conversation_id=address,
                                      conversation_type="dm")
    return None


def direct_account_target(account: BoundAccount) -> ConversationTarget | None:
    """Address this exact verified account, never another account of its owner."""
    return _target_from_ids(account.platform, (ident.value for ident in account.identifiers))


@dataclass(frozen=True)
class Persons:
    by_person: dict[str, PersonRef]
    index: dict[tuple[str, str], str] = field(repr=False)   # (platform, id_value) → person_id
    # (platform, id_value) → the exact account block that claimed it, built in the same loop as
    # `index` so the two can never disagree.
    # This is the view `index` cannot express: which of a person's accounts an id names.
    _accounts: dict[tuple[str, str], BoundAccount] = field(
        default_factory=dict, repr=False,
    )
    # Every person's Life360 membership(s), the source the presence collector
    # derives its circles from — so config.toml carries no ids.
    life360: tuple[Life360Membership, ...] = ()
    # former_person_id -> current person_id, built from every `former_person_ids` entry across
    # identity.toml.
    # A person_id absent from this dict resolves to itself.
    _subject_aliases: dict[str, str] = field(default_factory=dict)
    # fbid -> the Instagram `username` metadata recorded beside it, ONE account's pairing at a
    # time (`username` is an accepted, never-matchable `instagram` metadata key:
    # `nora.domain.identity.metadata_keys("instagram")`).
    # Keyed on the fbid, not the person_id, because a person may hold more than one Instagram
    # account with different handles (a `label`-disambiguated personal/business pair);
    # `nora.agent.outbound._mentions` already knows exactly which fbid THIS room's own roster
    # resolved to, so `instagram_handle` reads off that SAME account rather than guessing among
    # a person's several.
    _instagram_handles: dict[str, str] = field(default_factory=dict)
    # person_id -> every `igid` their Instagram blocks declare, KIND-aware.
    # `index` cannot answer this: it is `(platform, value) -> person_id` and drops the id kind,
    # so `platform_ids("instagram", p)` returns the fbid and the igid mixed — both decimal
    # strings, and handing an fbid to a route that wants an igid names a different account or
    # none, with no error anywhere.
    _instagram_igids: dict[str, frozenset[str]] = field(default_factory=dict)
    # An Instagram `username` (casefolded, no leading `@`) -> every person_id whose
    # `[[persons.<id>.instagram]]` block records it, whether or not the block also names an
    # `fbid`.
    # Still never MATCHED against a sender: a sender is resolved by platform id only.
    _instagram_usernames: dict[str, frozenset[str]] = field(default_factory=dict)
    # Every person_id whose block sets `social = false`: the social stream
    # reads nothing of theirs.
    _social_off: frozenset[str] = field(default_factory=frozenset)

    def subject_id_for(self, person_id: str) -> str:
        """The stable id to derive analytics under.
        Resolves a RETIRED person_id to whoever currently claims it; an id this dict does not
        mention (including a live, never-renamed person_id, or an id this identity.toml has never
        heard of at all) resolves to itself."""
        return self._subject_aliases.get(person_id, person_id)

    def former_ids_for(self, person_id: str) -> tuple[str, ...]:
        """The reverse of `subject_id_for`: every RETIRED id whose `former_person_ids` entry
        currently resolves
        to `person_id`.
        `_subject_aliases` only maps former → current (built once by `load_persons` from each
        block's `former_person_ids`), and `life360` memberships — by `load_persons`' own fail-closed
        construction (a `former_person_ids` entry colliding with a live `[persons.<id>]` block
        raises `PersonsError`) — can therefore only ever carry LIVE ids."""
        return tuple(
            former for former, current in self._subject_aliases.items()
            if current == person_id
        )

    def resolve(self, platform: str, sender_id: str) -> PersonRef | None:
        person_id = self.index.get((platform, sender_id))
        return self.by_person[person_id] if person_id else None

    def platform_ids(self, platform: str, person_id: str) -> frozenset[str]:
        """Every id form this person presents on `platform` — the reverse of `resolve`, read off
        the same one
        index so the two can never disagree.
        Needed by exactly one caller, and only for an OUTBOUND decision: `nora.agent.outbound` has a
        person and needs an id signal-cli will accept as a mention recipient, which is the opposite
        direction from every other consumer of this class."""
        return frozenset(
            value for (plat, value), pid in self.index.items()
            if plat == platform and pid == person_id
        )

    def account_for(self, platform: str, id_value: str) -> BoundAccount | None:
        """The exact account `id_value` names on `platform`, or None.
        `resolve` answers WHO; this answers WHICH account — the distinction `direct_target` cannot
        draw, since it picks from every id the person presents."""
        return self._accounts.get((platform, id_value))

    def accounts_for(
        self, person_id: str, platform: str | None = None
    ) -> tuple[BoundAccount, ...]:
        """Every distinct account `person_id` holds — on `platform` when given — in the file's own
        block order.
        Distinct on the matchable-identifier SET: a Life360 `member_id` legitimately repeats across
        one block per circle, and those blocks are ONE account (the circle split lives on `life360`,
        not here)."""
        pid = self.subject_id_for(person_id)
        out: list[BoundAccount] = []
        for acct in self._accounts.values():
            if acct.person_id == pid and (
                platform is None or acct.platform == platform
            ) and acct not in out:
                out.append(acct)
        return tuple(out)

    def direct_addresses(self, platform: str) -> frozenset[str]:
        """Every direct-message address on `platform` that belongs to somebody in `identity.toml` —
        the whole
        set a sender may send a 1:1 message to.
        The senders hold this and refuse any other direct address (`nora.platform.signal.send`,
        `nora.platform.whatsapp.send`), so a direct message to somebody outside `identity.toml`
        cannot leave, whichever path asked for it."""
        return frozenset(
            address for (plat, value) in self.index
            if plat == platform and (address := _direct_address(platform, value))
        )

    def direct_target(self, platform: str, person_id: str) -> ConversationTarget | None:
        """The 1:1 conversation with this person on `platform`, or None when they hold no account
        there that
        takes a direct message.
        Built from `identity.toml` alone: there is no other way to name a direct conversation, so a
        person who is not in the file has none."""
        return _target_from_ids(platform, self.platform_ids(platform, person_id))

    def instagram_handle(self, fbid: str) -> str | None:
        """The Instagram `username` the operator recorded beside `fbid`, or `None` — the literal
        wire text
        (`nora.platform.instagram.send`) Instagram's own mention API requires at a mention's span to
        render it as a chip, and never renders (confirmed against upstream mautrix-meta,
        `igconv/from-matrix.go` + `textfmt/from-matrix.go`: it builds the request as `"@" +
        mention.Name` over the recipient's OWN username, not the sender's display name for them) if
        that span is the display name Nora's prose names them by, which is all `identity.toml`
        guarantees on its own.
        `None` — no `username` on file for this exact fbid, or an fbid this file never heard of — is
        the ordinary, EXPECTED answer until an operator opts a person in; the caller degrades to
        today's behaviour (the mention metadata still carries the fbid, the rendered text stays
        whatever Nora wrote), never an error."""
        return self._instagram_handles.get(fbid)

    def instagram_username_owners(self, handle: str) -> frozenset[str]:
        """Every person_id whose Instagram block records `handle` as its `username`, compared
        casefolded with
        one leading `@` and surrounding whitespace removed.
        Empty for a handle nobody recorded, never a `KeyError`."""
        return self._instagram_usernames.get(instagram_username_key(handle), frozenset())

    def social_off(self, person_id: str) -> bool:
        """True when `person_id`'s block sets `social = false`: the social
        stream polls none of their accounts. A retired id answers for the
        person it now resolves to; an unknown person is not off."""
        return self.subject_id_for(person_id) in self._social_off

    def social_off_ids(self, among: Iterable[str] | None = None) -> frozenset[str]:
        """Every id an opted-out person's items may be recorded under: each person with `social =
        false` (of
        `among`, when given) and every retired id that resolves to them, so an item recorded before
        a rename is excluded as surely as one recorded after it."""
        off = self._social_off if among is None else {
            p for p in among if self.social_off(p)
        }
        return frozenset(
            i for p in off for i in (self.subject_id_for(p), *self.former_ids_for(
                self.subject_id_for(p)))
        )

    def instagram_igids(self, person_id: str) -> frozenset[str]:
        """Every Instagram `igid` (the public/social id) recorded for `person_id` — never an
        `fbid`, which
        `platform_ids` would mix in.
        An unknown person, or one with no `igid` on file, is an empty set — never a `KeyError`, for
        `platform_ids`' reason."""
        return self._instagram_igids.get(person_id, frozenset())

    def display_name(self, msg: NormalizedMessage) -> str:
        ref = self.resolve(msg.platform, msg.sender_id)
        if ref:
            return ref.name
        return msg.sender_name or sanitize_unmapped(msg.sender_id)

    def name_transcript(
        self, transcript: Sequence[TranscriptRow], *, platform: str
    ) -> tuple[TranscriptRow, ...]:
        """Fill each row's `person_name` from this index (DEC-80).
        Both context assemblers (`nora.engagement.context` for a tag, `nora.app.fire` for a
        reminder) call it, so the projection cannot drift between the two paths."""
        return tuple(
            row if row.is_nora or (ref := self.resolve(platform, row.sender_id)) is None
            else replace(row, person_name=ref.name, person_id=ref.person_id)
            for row in transcript
        )

    def room_members(self, listed: frozenset[str] | None) -> tuple[PersonRef, ...]:
        """The persons a room LISTS (`policy.toml` `persons`) that this file maps, by name, for
        `<room_members>`.
        Never the whole file: a roster fed the address book would list people who were never in the
        room."""
        if listed is None:
            return ()
        return tuple(sorted(
            (self.by_person[pid] for pid in listed if pid in self.by_person),
            # The id breaks a tie between two people of one name: a frozenset walks in hash
            # order, which changes per process, and the block is a cached, snapshot-compared
            # prefix.
            key=lambda ref: (ref.name, ref.person_id),
        ))


def instagram_username_key(handle: str) -> str:
    """The one normalisation an Instagram username is compared under: case
    folded, surrounding whitespace and ONE leading `@` removed."""
    text = str(handle).strip()
    return text.removeprefix("@").strip().casefold()


def _bound_account(
    platform: str,
    person_id: str,
    account: dict[str, str | int],
    metadata: frozenset[str],
) -> BoundAccount:
    """The account one `[[persons.<id>.<platform>]]` block binds."""
    return BoundAccount(
        person_id=person_id,
        platform=platform,
        label=str(account[ACCOUNT_LABEL_KEY])
        if ACCOUNT_LABEL_KEY in account else None,
        identifiers=frozenset(
            Identifier(platform=platform, kind=kind, value=str(value))
            for kind, value in account.items()
            if kind != ACCOUNT_LABEL_KEY and kind not in metadata
        ),
    )


def _subject_alias_map(parsed: _PersonsFile) -> dict[str, str]:
    """former → current person_id, fail-closed on live collisions and double claims."""
    subject_aliases: dict[str, str] = {}
    for person_id, entry in parsed.persons.items():
        for former in entry.former_person_ids:
            if former in parsed.persons:
                raise PersonsError(
                    f"former_person_ids entry {former!r} on "
                    f"[persons.{person_id}] collides with a LIVE "
                    f"[persons.{former}] block — a former id must not also "
                    "be a live person_id; remove one or the other"
                )
            if former in subject_aliases:
                raise PersonsError(
                    f"former_person_ids entry {former!r} is claimed by both "
                    f"[persons.{subject_aliases[former]}] and "
                    f"[persons.{person_id}] — an ambiguous merge is refused "
                    "rather than silently resolved to one of them"
                )
            subject_aliases[former] = person_id
    return subject_aliases


def load_persons(path: Path) -> Persons:
    path = Path(path).expanduser()
    if not path.exists():
        raise PersonsError(f"persons file not found: {path}")
    with path.open("rb") as f:
        try:
            data = tomllib.load(f)
        except tomllib.TOMLDecodeError as exc:
            raise PersonsError(f"invalid TOML in {path}: {exc}") from exc
    try:
        parsed = _PersonsFile.model_validate(data)
    except ValidationError as exc:
        raise PersonsError(str(exc)) from exc

    by_person: dict[str, PersonRef] = {}
    index: dict[tuple[str, str], str] = {}
    bound_accounts: dict[tuple[str, str], BoundAccount] = {}
    life360: list[Life360Membership] = []
    instagram_handles: dict[str, str] = {}
    instagram_igids: dict[str, set[str]] = {}
    instagram_usernames: dict[str, set[str]] = {}
    for person_id, entry in parsed.persons.items():
        # `name` is what Nora calls them out loud.
        # Fall back through the structured parts before the person_id, so a file that gives only
        # first/last still addresses them like a person rather than a key.
        name = entry.name or " ".join(
            p for p in (entry.first_name, entry.last_name) if p
        ) or person_id
        by_person[person_id] = PersonRef(
            person_id=person_id, name=name,
            first_name=entry.first_name or "", last_name=entry.last_name or "",
            aliases=tuple(entry.aliases),
        )
        # Every kind of every account flattens into one index, which is what makes all of a
        # person's accounts land on a single `person_id` (A2).
        for platform in PLATFORM_FIELDS:
            # (platform, value) → the index of the account block that claimed it, so the two
            # duplicate cases can be told apart below.
            # `tuple[str, ...]`, not `tuple[str, str]`: the life360/member_id branch below
            # widens the key with `circle_id` to a 3-tuple (a member_id legitimately repeats
            # across circles), so the dedup key is variable-length.
            claimed_by: dict[tuple[str, ...], int] = {}
            # One BoundAccount per distinct matchable-identifier set: a life360
            # member_id repeated across per-circle blocks stays ONE account.
            seen_accounts: dict[frozenset[Identifier], BoundAccount] = {}
            metadata = metadata_keys(platform)
            for account_no, account in enumerate(getattr(entry, platform) or ()):
                built = _bound_account(platform, person_id, account, metadata)
                acct = seen_accounts.setdefault(built.identifiers, built)
                if platform == "life360" and "member_id" in account:
                    # Retain the membership so presence can derive its circles from identity.
                    # circle_id is optional at parse; composition refuses to start on a tracked
                    # one that lacks it.
                    circle = account.get("circle_id")
                    life360.append(Life360Membership(
                        person_id=person_id,
                        member_id=str(account["member_id"]),
                        circle_id=str(circle) if circle is not None else None,
                    ))
                if (
                    platform == "instagram"
                    and "fbid" in account
                    and "username" in account
                ):
                    # Paired within THIS block, deliberately — `username` is metadata (never
                    # matched on), but it names a handle for ONE account, and a person may hold
                    # several with different ones.
                    # Reading it off the same `account` dict the `fbid` came from is what keeps
                    # the pairing correct for a personal/business pair; a person-level dict
                    # could not tell the two apart.
                    instagram_handles[str(account["fbid"])] = str(account["username"])
                if (
                    platform == "instagram" and "username" in account
                    and (key_ := instagram_username_key(str(account["username"])))
                ):
                    instagram_usernames.setdefault(key_, set()).add(person_id)
                if platform == "instagram" and "igid" in account:
                    # By KIND, read off the block, because the index below keeps only the value.
                    # Uniqueness is the index's own duplicate check (an igid under two people
                    # refuses to load), so this needs none of its own.
                    instagram_igids.setdefault(person_id, set()).add(str(account["igid"]))
                for kind, id_value in account.items():
                    if kind == ACCOUNT_LABEL_KEY or kind in metadata:
                        continue          # non-matchable: label / life360 circle_id
                    key = (platform, str(id_value))

                    # Same id in two of ONE person's blocks: the copy-paste-and-forget-to-edit
                    # mistake.
                    # Silent, because both blocks map to this person so the cross-person check
                    # never fires, while the id that was never pasted resolves to nobody — and
                    # under sealed sender that is often the only id Nora sees.
                    dedup_key: tuple[str, ...] = key
                    if platform == "life360" and kind == "member_id":
                        circle = account.get("circle_id")
                        dedup_key = (*key, str(circle) if circle is not None else "")

                    previous = claimed_by.get(dedup_key)
                    if previous is not None and previous != account_no:
                        raise PersonsError(
                            f"{person_id!r} lists ({platform}, {id_value}) in "
                            f"two different account blocks (#{previous + 1} and "
                            f"#{account_no + 1}) — did you copy the block and "
                            "forget to edit this id? The account whose real id "
                            "is missing would silently resolve to nobody."
                        )
                    claimed_by[dedup_key] = account_no

                    existing = index.get(key)
                    if existing is not None and existing != person_id:
                        raise PersonsError(
                            f"duplicate ({platform}, {id_value}) mapped to both "
                            f"{existing!r} and {person_id!r} — an ambiguous identity "
                            "would silently misattribute memory"
                        )
                    index[key] = person_id
                    bound_accounts[key] = acct

    return Persons(
        by_person=by_person, index=index, life360=tuple(life360),
        _accounts=bound_accounts,
        _subject_aliases=_subject_alias_map(parsed),
        _instagram_handles=instagram_handles,
        _instagram_igids={pid: frozenset(ids) for pid, ids in instagram_igids.items()},
        _instagram_usernames={
            handle: frozenset(pids) for handle, pids in instagram_usernames.items()
        },
        _social_off=frozenset(pid for pid, entry in parsed.persons.items() if not entry.social),
    )
