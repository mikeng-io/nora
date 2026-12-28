"""Index each person's accounts and each account's identifiers independently. Every presented id
resolves to one person; a parallel account view answers which account an id names."""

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
from .domain.lineage import PORTAL
from .domain.models import ConversationTarget, NormalizedMessage, PersonRef, TranscriptRow
from .domain.whatsapp_jid import parse_jid
from .persons_file import PLATFORM_FIELDS, _PersonsFile


class PersonsError(Exception):
    """A person mapping problem that must stop the process at startup."""


@dataclass(frozen=True)
class Life360Membership:
    """Match Life360 members by member ID and retain circle membership as metadata. A block with
    no circle_id is valid identity but uncollectable; presence refuses to start on one."""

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
    """Return the platform's direct recipient address or None for unsupported IDs."""
    if platform == "signal":
        return id_value if _UUID.match(id_value) or _E164.match(id_value) else None
    if platform == "whatsapp":
        if _E164.match(id_value):
            return f"{id_value[1:]}@s.whatsapp.net"
        if _DIGITS.match(id_value):
            return f"{id_value}@lid"
    return None


def names_private_chat(platform: str, conversation_id: str) -> bool:
    """Whether a conversation id is one person's address, so the chat is private, not a room."""
    address = conversation_id.strip()
    if platform == PORTAL:
        return True
    if platform == "whatsapp" and (jid := parse_jid(address)) is not None:
        # Every WhatsApp server but the group one names an account or a feed, never a room.
        return jid.server.lower() != "g.us"
    if platform == "telegram":
        return address.isascii() and address.isdecimal()  # The id of a group is negative.
    if platform == "signal":
        address = re.sub(r"^(PNI|ACI):", "", address, flags=re.IGNORECASE)
    return _direct_address(platform, address) is not None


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
    # (platform, id_value) → the exact account block that claimed it, built in
    # the same loop as `index` so the two can never disagree. This is the view
    # `index` cannot express: which of a person's accounts an id names.
    _accounts: dict[tuple[str, str], BoundAccount] = field(
        default_factory=dict, repr=False,
    )
    # Every person's Life360 membership(s), the source the presence collector
    # derives its circles from — so config.toml carries no ids.
    life360: tuple[Life360Membership, ...] = ()
    # Former person_id to current; unlisted IDs resolve to themselves.
    _subject_aliases: dict[str, str] = field(default_factory=dict)
    # Pair each messaging ID only with the username recorded on its own account.
    _instagram_handles: dict[str, str] = field(default_factory=dict)
    # Keep public IDs separately because the reverse index drops identifier kinds.
    _instagram_igids: dict[str, frozenset[str]] = field(default_factory=dict)
    # Preserve every owner of a case-folded username so the caller can resolve ambiguity. Never
    # matched against a sender, who resolves by platform id only.
    _instagram_usernames: dict[str, frozenset[str]] = field(default_factory=dict)
    # Every person_id whose block sets `social = false`: the social stream
    # reads nothing of theirs.
    _social_off: frozenset[str] = field(default_factory=frozenset)
    _suspended: frozenset[str] = field(default_factory=frozenset)

    def is_suspended(self, person_id: str) -> bool:
        return self.subject_id_for(person_id) in self._suspended

    def subject_id_for(self, person_id: str) -> str:
        """Fold retired IDs into their current analytics subject and leave unclaimed IDs
        unchanged."""
        return self._subject_aliases.get(person_id, person_id)

    def former_ids_for(self, person_id: str) -> tuple[str, ...]:
        """Scan the small alias map for retired IDs because live memberships alone cannot recover
        historical aliases. Avoid a second index that could drift. Insertion order is stable but has
        no semantic meaning."""
        return tuple(
            former for former, current in self._subject_aliases.items()
            if current == person_id
        )

    def resolve(self, platform: str, sender_id: str) -> PersonRef | None:
        person_id = self.index.get((platform, sender_id))
        return self.by_person[person_id] if person_id else None

    def platform_ids(self, platform: str, person_id: str) -> frozenset[str]:
        """Reverse the same index as resolve so both directions agree. An unknown person or
        platform is an empty set, never a KeyError; the caller picks the form to send."""
        return frozenset(
            value for (plat, value), pid in self.index.items()
            if plat == platform and pid == person_id
        )

    def account_for(self, platform: str, id_value: str) -> BoundAccount | None:
        """Identify the specific account or return None because a person can hold several on one
        platform."""
        return self._accounts.get((platform, id_value))

    def accounts_for(
        self, person_id: str, platform: str | None = None
    ) -> tuple[BoundAccount, ...]:
        """Preserve file order and deduplicate matchable ID sets because one Life360 member can span
        circles. Follow retired IDs and return no accounts for unknown people."""
        pid = self.subject_id_for(person_id)
        out: list[BoundAccount] = []
        for acct in self._accounts.values():
            if acct.person_id == pid and (
                platform is None or acct.platform == platform
            ) and acct not in out:
                out.append(acct)
        return tuple(out)

    def direct_addresses(self, platform: str) -> frozenset[str]:
        """Every direct address on this platform held by an active identity."""
        return frozenset(
            address for (plat, value), person_id in self.index.items()
            if plat == platform and not self.is_suspended(person_id)
            if (address := _direct_address(platform, value))
        )

    def direct_target(self, platform: str, person_id: str) -> ConversationTarget | None:
        """Prefer Signal ACI for sealed-sender stability and WhatsApp phone JID to match inbound
        chats. Sort within kinds for stable selection. None means no eligible account."""
        return _target_from_ids(platform, self.platform_ids(platform, person_id))

    def instagram_handle(self, fbid: str) -> str | None:
        """Return the wire username paired with this messaging ID or None if absent."""
        return self._instagram_handles.get(fbid)

    def instagram_username_owners(self, handle: str) -> frozenset[str]:
        """Return all normalized username matches because only the caller knows the room scope."""
        return self._instagram_usernames.get(instagram_username_key(handle), frozenset())

    def social_off(self, person_id: str) -> bool:
        """True when `person_id`'s block sets `social = false`: the social
        stream polls none of their accounts. A retired id answers for the
        person it now resolves to; an unknown person is not off."""
        return self.subject_id_for(person_id) in self._social_off

    def social_off_ids(self, among: Iterable[str] | None = None) -> frozenset[str]:
        """Include retired aliases so opting out excludes records under every prior identity."""
        off = self._social_off if among is None else {
            p for p in among if self.social_off(p)
        }
        return frozenset(
            i for p in off for i in (self.subject_id_for(p), *self.former_ids_for(
                self.subject_id_for(p)))
        )

    def instagram_igids(self, person_id: str) -> frozenset[str]:
        """Return all public Instagram IDs without choosing between accounts or mixing in messaging
        IDs."""
        return self._instagram_igids.get(person_id, frozenset())

    def display_name(self, msg: NormalizedMessage) -> str:
        ref = self.resolve(msg.platform, msg.sender_id)
        if ref:
            return ref.name
        return msg.sender_name or sanitize_unmapped(msg.sender_id)

    def name_transcript(
        self, transcript: Sequence[TranscriptRow], *, platform: str
    ) -> tuple[TranscriptRow, ...]:
        """Label transcripts by platform and sender ID so tags and reminders use the same canonical
        names. Self-set profile names cannot establish identity. Leave Nora's own rows to the
        configured display name."""
        return tuple(
            row if row.is_nora or (ref := self.resolve(platform, row.sender_id)) is None
            else replace(row, person_name=ref.name, person_id=ref.person_id)
            for row in transcript
        )

    def room_members(self, listed: frozenset[str] | None) -> tuple[PersonRef, ...]:
        """Limit names to mapped people explicitly listed in this room. A wildcard names nobody
        because membership would require a live roster."""
        if listed is None:
            return ()
        return tuple(sorted(
            (self.by_person[pid] for pid in listed if pid in self.by_person),
            # The id breaks a tie between two people of one name: a frozenset
            # walks in hash order, which changes per process, and the block is
            # a cached, snapshot-compared prefix.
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


def load_persons(path: Path, *, source: bytes | None = None) -> Persons:
    path = Path(path).expanduser()
    if source is None and not path.exists():
        raise PersonsError(f"persons file not found: {path}")
    try:  # `source`: the bytes already read, so what is parsed is what is recorded
        data = tomllib.loads((path.read_bytes() if source is None else source).decode())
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
        # `name` is what Nora calls them out loud. Fall back through the
        # structured parts before the person_id, so a file that gives only
        # first/last still addresses them like a person rather than a key.
        name = entry.name or " ".join(
            p for p in (entry.first_name, entry.last_name) if p
        ) or person_id
        by_person[person_id] = PersonRef(
            person_id=person_id, name=name,
            first_name=entry.first_name or "", last_name=entry.last_name or "",
            aliases=tuple(entry.aliases),
        )
        # Every account identifier resolves to its holder's person id.
        for platform in PLATFORM_FIELDS:
            # Track the claiming account block. Include circle ID for Life360 because membership can
            # repeat across circles.
            claimed_by: dict[tuple[str, ...], int] = {}
            # One BoundAccount per distinct matchable-identifier set: a life360
            # member_id repeated across per-circle blocks stays ONE account.
            seen_accounts: dict[frozenset[Identifier], BoundAccount] = {}
            metadata = metadata_keys(platform)
            for account_no, account in enumerate(getattr(entry, platform) or ()):
                built = _bound_account(platform, person_id, account, metadata)
                acct = seen_accounts.setdefault(built.identifiers, built)
                if platform == "life360" and "member_id" in account:
                    # Keep circle metadata for presence. Parsing permits omission but tracking
                    # requires a circle at composition.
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
                    # Pair usernames within the same block because one person may have multiple
                    # accounts.
                    instagram_handles[str(account["fbid"])] = str(account["username"])
                if (
                    platform == "instagram" and "username" in account
                    and (key_ := instagram_username_key(str(account["username"])))
                ):
                    instagram_usernames.setdefault(key_, set()).add(person_id)
                if platform == "instagram" and "igid" in account:
                    # Extract public IDs before indexing because the reverse mapping discards kind.
                    instagram_igids.setdefault(person_id, set()).add(str(account["igid"]))
                for kind, id_value in account.items():
                    if kind == ACCOUNT_LABEL_KEY or kind in metadata:
                        continue          # non-matchable: label / life360 circle_id
                    key = (platform, str(id_value))

                    # Catch duplicate blocks separately because cross-person checks cannot detect
                    # duplicates owned by one person. A Life360 member_id key also carries
                    # circle_id, since one account legitimately repeats across circles.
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
        _suspended=frozenset(pid for pid, entry in parsed.persons.items() if entry.suspended),
    )
