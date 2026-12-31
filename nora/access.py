"""Read identity and grants through the selected backend. Managed outages must surface as
unavailable without falling back to files. Social opt-outs span all aliases."""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable, Collection, Iterable, Sequence
from dataclasses import replace
from typing import TYPE_CHECKING, Any, cast

from nora._empty_persons import EmptyPersons, SocialPreferenceUnavailableError
from nora._file_access import check_file_scope
from nora._managed_addresses import Presented, direct_on, presented_by
from nora._member_lists import member_lists, on_any_list, rooms_with_unnamed
from nora.domain.access_contract import Action
from nora.domain.acquaintances import AcquaintanceLink
from nora.domain.identity import BoundAccount, Identifier, listed_units
from nora.domain.lineage import PORTAL, LineageSnapshot
from nora.domain.managed import (
    AccessQuestion,
    AccessUnreadError,
    CheckResult,
    ManagedMembership,
    ManagedPerson,
    MembershipState,
    OutcomeStatus,
    PersonLifecycle,
    Verdict,
    room_scope_id,
    social_choice_id,
    split_room_scope_id,
)
from nora.domain.managed_ports import BindingStore, IdentityRegistry, TopologySource
from nora.domain.management import Scope, ScopeKind
from nora.domain.models import (
    ConversationTarget,
    NormalizedMessage,
    PersonRef,
    TranscriptRow,
)
from nora.domain.presence_circles import CircleUnavailableError
from nora.domain.social_consent import known_off
from nora.domain.whatsapp_jid import direct_identifier
from nora.persons import (
    Life360Membership,
    Persons,
    _target_from_ids,
    sanitize_unmapped,
)
from nora.policy import Policy

if TYPE_CHECKING:
    # Annotations only: this root module must not import `nora.people` —
    # `nora.people.app.managed` already imports THIS module, and the root
    # package init would close a cycle through the adapter layer.
    AuthorityService = Any


def _ref(person: ManagedPerson) -> PersonRef:
    """The name view of a managed person (aliases are file-only data)."""
    return PersonRef(
        person_id=person.person_id,
        name=person.display_name or person.person_id,
    )


async def _tells_nobody(platform: str, conversation_id: str) -> bool:
    return False


class IdentityAccess:
    """Use the same canonical grants and lifecycle checks everywhere. Only file mode can answer
    descriptive reads from local files."""

    def __init__(
        self,
        *,
        bindings: BindingStore | None = None,
        authority: AuthorityService | None = None,
        topology: TopologySource | None = None,
        registry: IdentityRegistry | None = None,
        presence_accounts: Any = None,
        file_persons: Persons | None = None,
        file_policy: Policy | None = None,
    ) -> None:
        if file_persons is None and any(
            value is None
            for value in (bindings, authority, topology, registry)
        ):
            raise ValueError("managed identity reads require all authority collaborators")
        if file_policy is not None and file_persons is None:
            raise ValueError("file authority requires its file identity source")
        self._bindings = cast(BindingStore, bindings)
        self._authority = cast(Any, authority)
        self._topology = cast(TopologySource, topology)
        self._registry = cast(IdentityRegistry, registry)
        self._presence_accounts = presence_accounts
        self._persons = file_persons
        self._descriptive = file_persons if file_persons is not None else EmptyPersons()
        self._policy = file_policy
        # Alias snapshot for the SYNC consumers (`former_ids_for`,
        # `subject_id_for`); `refresh_aliases` reloads on a TTL — file mode
        # reads live `Persons`, and empty is an honest absence.
        self._alias_map: dict[str, tuple[str, ...]] = {}
        self._alias_canonical: dict[str, str] = {}
        self._account_holders: dict[tuple[str, str], str] = {}
        #: `[media.recognition] group_pictures`, set by whoever read the config.
        self.names_in_rooms = False
        #: `nora.agent.face_names`, set by whoever reads member lists; until then no chat is told.
        self.tells_faces: Callable[[str, str], Awaitable[bool]] = _tells_nobody
        #: Which acquaintance is whom in a unit, set by whoever opens the graph; None is unread.
        self.acquaintance_links: (
            Callable[[str], Awaitable[tuple[AcquaintanceLink, ...]]] | None) = None
        self._alias_ts = 0.0
        self._known: tuple[PersonRef, ...] = ()

    def persons_view(self) -> Any:
        """The descriptive `Persons`-shaped read for sync consumers —
        the loaded file index under the file backend, an empty view
        under managed (file data is never the managed fallback)."""
        return self._descriptive

    @property
    def is_file_backend(self) -> bool:
        return self._persons is not None

    @property
    def live_social_off(self) -> Callable[[Collection[str]], Awaitable[frozenset[str]]] | None:
        """What a reader of stored posts asks about their posters at each read; None under files,
        whose loaded set already answers."""
        return None if self.is_file_backend else self.social_off_ids

    def known_refs(self) -> Collection[PersonRef]:
        """Everybody known, for a sync caller: under managed, as of the last alias refresh."""
        return self._known if self._persons is None else self._persons.by_person.values()

    @classmethod
    def for_files(cls, persons: Persons, policy: Policy | None) -> IdentityAccess:
        """Read Persons and Policy directly to keep this module importable from the people
        application."""
        return cls(file_persons=persons, file_policy=policy)

    # ------------------------------------------------------------------
    # exact-account identity
    # ------------------------------------------------------------------

    async def resolve_account(
        self, platform: str, value: str
    ) -> BoundAccount | None:
        """The bound account any matchable `(platform, value)` names, or None."""
        if self._persons is not None:
            return self._persons.account_for(platform, value)
        return await self._bindings.resolve(platform, value)

    async def account_for(
        self, platform: str, kind: str, value: str
    ) -> BoundAccount | None:
        if self._persons is not None:
            account = self._persons.account_for(platform, value)
            if account is None:
                return None
            # The file's index is flat (platform, value): confirm the
            # account really carries an identifier of THIS kind.
            ident = Identifier(platform=platform, kind=kind, value=value)
            return account if ident in account.identifiers else None
        return await self._bindings.account_for(platform, kind, value)

    async def accounts_for(
        self, person_id: str, platform: str | None = None
    ) -> tuple[BoundAccount, ...]:
        if self._persons is not None:
            accounts = self._persons.accounts_for(person_id)
        else:
            accounts = await self._bindings.accounts_for(person_id)
        return tuple(
            a for a in accounts if platform is None or a.platform == platform
        )

    async def platform_ids(self, platform: str, person_id: str) -> frozenset[str]:
        """Every matchable id value the person presents on `platform`."""
        if platform == PORTAL:
            holder = await self._portal_person(person_id)
            return frozenset({holder}) if holder is not None else frozenset()
        if self._persons is not None:
            return self._persons.platform_ids(platform, person_id)
        return frozenset(
            i.value
            for a in await self._bindings.accounts_for(person_id)
            if a.platform == platform
            for i in a.identifiers
        )

    async def direct_target(
        self, platform: str, person_id: str
    ) -> ConversationTarget | None:
        """The 1:1 conversation with this person on `platform` — the same
        id-ranking the file backend applies, over bound accounts."""
        return _target_from_ids(platform, await self.platform_ids(platform, person_id))

    async def direct_holder(self, platform: str, address: str) -> str | None:
        """Resolve the person who holds a direct conversation's address."""
        identifier = direct_identifier(platform, address)
        if identifier is None:
            return None
        if platform == PORTAL:
            return await self._portal_person(identifier)
        person = await self.resolve_ref(platform, identifier)
        return person.person_id if person is not None else None

    async def direct_owner(self, platform: str, address: str) -> str | None:
        """The canonical person who holds a direct conversation's address, or None."""
        holder = await self.direct_holder(platform, address)
        if holder is None:
            return None
        return await self.canonical_person(holder) or holder

    async def direct_addresses(self, platform: str) -> frozenset[str]:
        """Every direct-message address on `platform` belonging to a known
        ACTIVE person — the outbound DM allowlist."""
        return (await self.direct_addresses_on({platform}))[platform]

    async def direct_addresses_on(self, platforms: set[str]) -> dict[str, frozenset[str]]:
        """`direct_addresses` of each of `platforms`, managed ones from one read."""
        portal = {PORTAL: frozenset(ref.person_id for ref in await self.person_refs())
                  } if PORTAL in platforms else {}
        others = platforms - {PORTAL}
        if self._persons is not None:
            return portal | {p: self._persons.direct_addresses(p) for p in others}
        return portal | (await direct_on(self._bindings, others) if others else {})

    async def presented_by(self, person_id: str) -> Presented | None:
        """A managed person's `identity_ids`, and every `(platform, value)` they present."""
        return await presented_by(self._bindings, person_id)

    async def dm_address_allowed(self, platform: str, address: str) -> bool:
        """Whether a 1:1 to `address` may leave — the per-call read the
        senders' `dm_recipients` set stood in for. An outage raises (the
        send fails), never an allow."""
        if self._persons is not None:
            return address in self._persons.direct_addresses(platform)
        account = await self._bindings.resolve(platform, address)
        if account is None:
            return False
        person = await self.person(account.person_id)
        return person is not None and person.lifecycle is PersonLifecycle.ACTIVE

    # ------------------------------------------------------------------
    # person views
    # ------------------------------------------------------------------

    async def person(self, person_id: str) -> ManagedPerson | None:
        if self._persons is not None:
            ref = self._persons.by_person.get(
                self._persons.subject_id_for(person_id)
            )
            if ref is None:
                return None
            return ManagedPerson(
                person_id=ref.person_id,
                lifecycle=(
                    PersonLifecycle.SUSPENDED if self._persons.is_suspended(ref.person_id)
                    else PersonLifecycle.ACTIVE
                ),
                display_name=ref.name,
            )
        return await self._bindings.person(person_id)  # by a former id too

    async def person_ref(
        self, person_id: str, *, scope: Scope | None = None
    ) -> PersonRef | None:
        """Resolve retired IDs to survivors even when suspended. Use the nearest room, unit or
        instance nickname before the global name. Propagate lookup errors to prevent stale or
        cross-scope names."""
        if self._persons is not None:
            return self._persons.by_person.get(
                self._persons.subject_id_for(person_id)
            )
        person = await self.person(person_id)
        if person is None:
            return None
        if scope is None:
            return _ref(person)
        scoped = await self._scoped_name(person.person_id, scope)
        if scoped is None:
            return _ref(person)
        return PersonRef(
            person_id=person.person_id,
            name=scoped,
        )

    async def _scoped_name(self, person_id: str, scope: Scope) -> str | None:
        """The nearest nickname on `scope`'s room→unit→instance ancestry."""
        current: Scope | None = scope
        while current is not None:
            nickname = await self._bindings.scoped_name_for(
                person_id=person_id, scope=current)
            if nickname is not None:
                return nickname
            current = await self._topology.parent_of(current)
        return None

    async def resolve_ref(
        self, platform: str, sender_id: str, *, scope: Scope | None = None
    ) -> PersonRef | None:
        """Resolve the sender within the trusted name scope, returning None for an unmapped
        account."""
        if platform == PORTAL:
            holder = await self._portal_person(sender_id)
            if holder is None:
                return None
            if self._persons is not None:
                return self._persons.by_person[holder]
            return await self.person_ref(holder, scope=scope)
        if self._persons is not None:
            return self._persons.resolve(platform, sender_id)
        account = await self._bindings.resolve(platform, sender_id)
        if account is None:
            return None
        return await self.person_ref(account.person_id, scope=scope)

    async def person_refs(self) -> tuple[PersonRef, ...]:
        """The ACTIVE-person roster — managed mode's `by_person.values()`."""
        if self._persons is not None:
            return tuple(
                sorted(
                    (ref for ref in self._persons.by_person.values()
                     if not self._persons.is_suspended(ref.person_id)),
                    key=lambda r: (r.name.casefold(), r.person_id),
                )
            )
        await self.refresh_aliases()
        return tuple(_ref(p) for p in await self._bindings.persons())

    async def room_refs(
        self, platform: str, conversation_id: str
    ) -> tuple[PersonRef, ...]:
        """List room-scoped names from declared or recorded membership. Open file rooms have no
        enumerable roster; a portal room's people are its holder alone."""
        if platform == PORTAL:
            holder = await self.resolve_ref(platform, conversation_id)
            return (holder,) if holder is not None else ()
        if self._persons is not None:
            if self._policy is None:
                raise RuntimeError("file room authority is unavailable")
            convo = self._policy.conversation(platform, conversation_id)
            listed = convo.persons if convo is not None else frozenset()
            return self._persons.room_members(listed)
        scope = Scope(ScopeKind.ROOM, room_scope_id(platform, conversation_id))
        out = [
            ref
            for m in await self._bindings.members_of(scope)
            if m.state is MembershipState.MEMBER
            if (ref := await self.person_ref(m.person_id, scope=scope)) is not None
        ]
        return tuple(sorted(out, key=lambda r: (r.name.casefold(), r.person_id)))

    async def canonical_person(self, person_id: str) -> str | None:
        if self._persons is not None:
            return self._persons.subject_id_for(person_id)
        return await self._bindings.canonical_person(person_id)

    async def _portal_person(self, person_id: str) -> str | None:
        """On the portal an address is a person id: its canonical, known, active person."""
        if self._persons is None:
            standing = (await self._bindings.standings_of((person_id,))).get(person_id)
            person = None if standing is None else standing.person
        else:
            person = await self.person(person_id)
        return (person.person_id if person is not None
                and person.lifecycle is PersonLifecycle.ACTIVE else None)

    async def refresh_aliases(self, *, ttl_seconds: float = 60.0) -> None:
        """Refresh stale managed aliases and propagate outages. File lookups fold aliases live."""
        if self._persons is not None:
            return
        now = time.monotonic()
        if now - self._alias_ts < ttl_seconds:
            return
        forward: dict[str, tuple[str, ...]] = {}
        reverse: dict[str, str] = {}
        people = await self._bindings.persons()
        for p in people:
            formers = await self._bindings.former_persons(p.person_id)
            forward[p.person_id] = tuple(formers)
            for f in formers:
                reverse[f] = p.person_id
        accounts = await self._bindings.identifiers_of(tuple(forward))
        self._account_holders = {held: p for p, those in accounts.items() for held in those}
        self._alias_map, self._alias_canonical, self._alias_ts = forward, reverse, now
        self._known = tuple(_ref(p) for p in people)

    def account_person(self, platform: str, value: str) -> str | None:
        """Whose account this is, for a sync caller: under managed, as of the last alias refresh."""
        if self._persons is None:
            return self._account_holders.get((platform, value))
        ref = self._persons.resolve(platform, value)
        return None if ref is None else ref.person_id

    def private_person(self, platform: str, conversation_id: str) -> str | None:
        """Whose private room this is, for a sync caller: the one person the file lists for it,
        or under managed the holder of its address as of the last alias refresh."""
        if self._persons is None:
            identifier = direct_identifier(platform, conversation_id)
            return None if identifier is None else self.account_person(platform, identifier)
        room = self._policy and self._policy.conversation(platform, conversation_id)
        listed = tuple(room.persons or ()) if room else ()
        return listed[0] if len(listed) == 1 else None

    def subject_id_for(self, person_id: str) -> str:
        """The canonical person id — `Persons.subject_id_for`'s selected-
        backend form, served from the alias snapshot under managed."""
        if self._persons is not None:
            return self._persons.subject_id_for(person_id)
        return self._alias_canonical.get(person_id, person_id)

    def former_ids_for(self, person_id: str) -> tuple[str, ...]:
        """Retired ids of this person's canonical id — the managed answer to
        `Persons.former_ids_for` for the sync adaptors."""
        if self._persons is not None:
            return self._persons.former_ids_for(person_id)
        return self._alias_map.get(self._alias_canonical.get(person_id, person_id), ())

    async def identity_ids(self, person_id: str) -> tuple[str, ...] | None:
        """The selected canonical identity followed by its original ids; None means unknown."""
        if self._persons is None:
            return await self._bindings.identity_ids(person_id)
        canonical = self._persons.subject_id_for(person_id)
        if canonical not in self._persons.by_person:
            return None
        return (canonical, *sorted(self._persons.former_ids_for(canonical)))

    async def former_persons(self, person_id: str) -> tuple[str, ...]:
        """Every retired id folding into this person — the reverse read a
        fold of historical references (analytics, retained rows) needs."""
        if self._persons is not None:
            return self._persons.former_ids_for(
                self._persons.subject_id_for(person_id)
            )
        return await self._bindings.former_persons(person_id)

    async def person_lifecycle(self, person_id: str) -> PersonLifecycle | None:
        if self._persons is not None:
            return (
                PersonLifecycle.SUSPENDED if self._persons.is_suspended(person_id)
                else PersonLifecycle.ACTIVE
            )
        return await self._bindings.person_lifecycle(person_id)

    async def identity_held(self, person_id: str) -> bool:
        if self._persons is not None:
            return False
        return await self._bindings.identity_held(person_id)

    async def member_units(self, person_id: str) -> tuple[str, ...]:
        """Current membership projected into its containing units: the file's conversations, or
        managed membership."""
        if self._persons is not None:
            return (listed_units(self._policy.conversations, person_id,
                                 self._persons.subject_id_for)
                    if self._policy is not None else ())
        canonical = await self.canonical_person(person_id)
        if canonical is None:
            return ()
        return tuple(sorted({unit for _, unit in await member_lists(
            self._bindings, self._topology, canonical)}))

    async def in_a_unit(self, person_id: str) -> bool:
        """Whether `member_units` names any, where one readable list is enough for a yes."""
        if self._persons is not None:
            return bool(await self.member_units(person_id))
        canonical = await self.canonical_person(person_id)
        return canonical is not None and await on_any_list(
            self._bindings, self._topology, canonical)

    async def let_in(
        self, people: Collection[tuple[str, ...]], unit: str | None, *,
        ways_in: Collection[tuple[str, str]],
    ) -> frozenset[tuple[str, ...]]:
        """Which of `people`, by all their ids, are active members of `unit`, or of any, on a list
        not open to just anyone, are read socially, and could sign in: `ways_in` names platforms
        and the kind of id each asks for. Raises when any of it is unread; files say nobody."""
        if self._persons is not None:
            return frozenset()
        off = await known_off(self.social_off_ids, {ids[0] for ids in people})
        people = [ids for ids in people if ids[0] not in off and any(
            (named.platform, named.kind) in ways_in
            for account in await self._bindings.accounts_for(ids[0])
            for named in account.identifiers)]
        lists = {ids: {scope for scope, of in await member_lists(
                           self._bindings, self._topology, ids[0])
                       if unit is None or of == unit}
                 for ids in people
                 if await self.person_lifecycle(ids[0]) is PersonLifecycle.ACTIVE}
        shut = await self._shut(frozenset().union(*lists.values()))
        if None in shut.values():
            raise RuntimeError("who may see a room cannot be read")
        return frozenset(ids for ids, held in lists.items() if any(shut[scope] for scope in held))

    async def _shut(self, scopes: Collection[Scope]) -> dict[Scope, bool | None]:
        """Whether just anyone may neither see nor speak in each; None for one nobody knows."""
        asked = [(scope, action) for scope in scopes for action in (Action.VIEW, Action.SPEAK)]
        verdicts = [r.verdict for r in (
            await self._authority.check_many(tuple(
                AccessQuestion(scope, None, action) for scope, action in asked))
            if self._policy is None else
            [check_file_scope(self._policy, scope, None, action.value) for scope, action in asked])]
        if Verdict.UNAVAILABLE in verdicts:
            raise RuntimeError("who may see a room cannot be read")
        both = zip(verdicts[::2], verdicts[1::2], strict=True)
        return {scope: None if Verdict.UNKNOWN_SCOPE in pair else Verdict.ALLOWED not in pair
                for scope, pair in zip(scopes, both, strict=True)}

    async def rooms_naming(self, rooms: Collection[tuple[str, str]]) -> frozenset[tuple[str, str]]:
        """`closed_rooms`, whose pictures may name people; none while that is not switched on."""
        return await self.closed_rooms(rooms) if self.names_in_rooms else frozenset()

    async def closed_rooms(self, rooms: Collection[tuple[str, str]]) -> frozenset[tuple[str, str]]:
        """Of these group rooms, by platform and conversation id, those that just anyone may neither
        see nor speak in. Raises when it cannot be read."""
        if not rooms:
            return frozenset()
        scopes = {Scope(ScopeKind.ROOM, room_scope_id(*room)): room for room in rooms}
        return frozenset(scopes[scope] for scope, shut in (await self._shut(tuple(scopes))).items()
                         if shut)

    async def members_of(self, scope: Scope) -> tuple[ManagedMembership, ...]:
        if self._persons is not None:
            return ()  # the file keeps no membership records
        return await self._bindings.members_of(scope)

    # ------------------------------------------------------------------
    # names on transcripts
    # ------------------------------------------------------------------

    async def display_name(
        self, msg: NormalizedMessage, *, scope: Scope | None = None
    ) -> str:
        ref = await self.resolve_ref(
            msg.platform, msg.sender_id, scope=scope)
        return ref.name if ref else (msg.sender_name or sanitize_unmapped(msg.sender_id))

    async def name_transcript(
        self, transcript: Sequence[TranscriptRow], *, platform: str,
        scope: Scope | None = None,
    ) -> tuple[TranscriptRow, ...]:
        """Name transcript rows in the trusted scope, falling back to global names only when no
        nearer nickname applies."""
        if self._persons is not None:
            return self._persons.name_transcript(transcript, platform=platform)
        # Once for each sender, because naming one takes several reads.
        senders = dict.fromkeys(row.sender_id for row in transcript if not row.is_nora)
        refs = {sender: await self.resolve_ref(platform, sender, scope=scope)
                for sender in senders}
        return tuple(
            row if row.is_nora or (ref := refs[row.sender_id]) is None
            else replace(row, person_name=ref.name, person_id=ref.person_id)
            for row in transcript)

    # ------------------------------------------------------------------
    # grants — `Policy.is_allowed`'s selected-backend replacement
    # ------------------------------------------------------------------

    async def check(
        self, *, scope: Scope, person_id: str, permit: Action | str
    ) -> CheckResult:
        """Ask the selected backend about a resolved identity at this scope."""
        if self._policy is not None:
            persons = cast(Persons, self._persons)
            person_id = persons.subject_id_for(person_id)
            permit_name = permit.value if isinstance(permit, Action) else permit
            return check_file_scope(
                self._policy, scope, person_id, permit_name,
                suspended=persons.is_suspended(person_id),
            )
        return await self._authority.check(
            scope=scope, person_id=person_id, permit=permit
        )

    async def permitted(
        self, *, platform: str, conversation_id: str,
        person_id: str | None, permit: Action | str = "speak",
    ) -> CheckResult:
        """Check room access for both resolved and unresolved senders against the selected
        backend."""
        await self.refresh_aliases()
        if self._policy is not None:
            persons = cast(Persons, self._persons)
            canonical = persons.subject_id_for(person_id) if person_id is not None else None
            permit_name = permit.value if isinstance(permit, Action) else permit
            return self._policy.check_room(
                platform, conversation_id, canonical, permit_name,
                suspended=canonical is not None and persons.is_suspended(canonical),
            )
        scope = Scope(ScopeKind.ROOM, room_scope_id(platform, conversation_id))
        return await self._authority.check(
            scope=scope, person_id=person_id, permit=permit
        )

    async def permitted_each(
        self, rooms: Sequence[tuple[str, str, Action]], *, person_id: str,
    ) -> tuple[CheckResult, ...]:
        """`permitted` of one person for each `(platform, conversation id, action)`, managed ones
        in one question."""
        if self._policy is not None:
            return tuple([await self.permitted(
                platform=platform, conversation_id=conversation_id, person_id=person_id,
                permit=permit) for platform, conversation_id, permit in rooms])
        if not rooms:
            return ()
        await self.refresh_aliases()
        results: tuple[CheckResult, ...] = await self._authority.check_many(tuple(
            AccessQuestion(Scope(ScopeKind.ROOM, room_scope_id(platform, conversation_id)),
                           person_id, permit)
            for platform, conversation_id, permit in rooms))
        return results

    async def scope_admitted(
        self, platform: str, conversation_id: str
    ) -> bool:
        """Whether the room itself is admitted — `policy.conversation`'s
        selected-backend form. Topology answers both backends: the file
        topology reads the same policy table, so semantics are identical."""
        if platform == PORTAL and await self._portal_person(conversation_id) is None:
            return False
        if self._policy is not None:
            return self._policy.conversation(platform, conversation_id) is not None
        scope = Scope(ScopeKind.ROOM, room_scope_id(platform, conversation_id))
        await self._topology.refresh()
        return await self._topology.scope_exists(scope)

    # ------------------------------------------------------------------
    # Descriptive profile; managed social opt-outs come from the registry.
    # ------------------------------------------------------------------

    async def social_off(self, person_id: str) -> bool:
        """Any retired or surviving ID can opt out the entire person. Unreadable managed preferences
        raise."""
        if self._persons is not None:
            return self._persons.social_off(person_id)
        return await self._opted_out(await self._preference_ids(person_id))

    async def social_off_ids(
        self, among: Iterable[str] | None = None
    ) -> frozenset[str]:
        """Include every alias of each opted-out person. Managed reads require explicit candidates
        because the active roster omits inactive identities."""
        if self._persons is not None:
            return self._persons.social_off_ids(among)
        if among is None:
            raise SocialPreferenceUnavailableError(
                "managed opt-out enumeration has no inactive-or-retired "
                "roster contract — a whole-roster answer would be partial"
            )
        out: set[str] = set()
        for person_id in among:
            ids = await self._preference_ids(person_id)
            if await self._opted_out(ids):
                out.update(ids)
        return frozenset(out)

    async def _preference_ids(self, person_id: str) -> tuple[str, ...]:
        """The canonical subject and historical aliases retaining a preference."""
        canonical = await self._bindings.canonical_person(person_id)
        if canonical is None:
            raise SocialPreferenceUnavailableError(f"unknown person {person_id!r}")
        return (canonical, *await self._bindings.former_persons(canonical))

    async def _opted_out(self, ids: tuple[str, ...]) -> bool:
        """Refuse social reads when any retained identity opts out or cannot answer."""
        for external_id in ids:
            outcome, traits = await self._registry.identity_traits(
                external_id=external_id
            )
            # An id the registry never held leaves it to what the person chose themselves.
            if (external_id != ids[0] and outcome.status is OutcomeStatus.DENIED
                    and await self._bindings.operation(social_choice_id(ids[0])) is not None):
                continue
            if outcome.status is not OutcomeStatus.COMPLETE or traits is None:
                raise SocialPreferenceUnavailableError(
                    f"preference read for {external_id!r}: {outcome.status.value}"
                )
            enabled = traits.get("social")
            if not isinstance(enabled, bool):
                raise SocialPreferenceUnavailableError(
                    f"missing or malformed social preference on {external_id!r}"
                )
            if not enabled:
                return True
        return False

    async def instagram_handle(self, fbid: str) -> str | None:
        if self._persons is None:
            return None  # per-identifier username metadata is file-only
        return self._persons.instagram_handle(fbid)

    async def instagram_username_owners(self, handle: str) -> frozenset[str]:
        if self._persons is None:
            return frozenset()
        return self._persons.instagram_username_owners(handle)

    async def instagram_igids(self, person_id: str) -> frozenset[str]:
        """`igid` identifiers — derivable from bound accounts under managed."""
        if self._persons is not None:
            return self._persons.instagram_igids(person_id)
        return frozenset(
            i.value
            for a in await self.accounts_for(person_id, platform="instagram")
            for i in a.identifiers
            if i.kind == "igid"
        )

    async def life360_memberships(self) -> tuple[Life360Membership, ...]:
        """Current selected provider memberships; absence of a managed source is unavailable."""
        if self._persons is not None:
            return self._persons.life360
        if self._presence_accounts is None:
            raise CircleUnavailableError("current provider circle source is unavailable")
        return await self._presence_accounts.current_memberships()

    async def current_circles(self) -> dict[str, frozenset[str]]:
        """Who shares each selected circle now, recorded first where this access records; without
        a managed source it is unavailable."""
        if self._presence_accounts is None:
            raise CircleUnavailableError("current provider circle source is unavailable")
        circles: dict[str, frozenset[str]] = await self._presence_accounts.current_circles()
        return circles

    async def life360_refs(
        self, *, scope: Scope | None = None,
    ) -> tuple[tuple[Life360Membership, PersonRef], ...]:
        if self._persons is not None:
            return await self._life360_refs(self._persons.life360, scope)
        if self._presence_accounts is None:
            raise CircleUnavailableError("current provider circle source is unavailable")
        async with self._presence_accounts.reading() as memberships:
            return await self._life360_refs(memberships, scope)

    async def _life360_refs(
        self, memberships: tuple[Life360Membership, ...], scope: Scope | None,
    ) -> tuple[tuple[Life360Membership, PersonRef], ...]:
        rows = []
        for row in memberships:
            person = await self.person(row.person_id)
            ref = await self.person_ref(row.person_id, scope=scope)
            if person is None or not person.display_name.strip() or ref is None:
                raise CircleUnavailableError("current circle name is unavailable")
            rows.append((row, ref))
        return tuple(rows)

    async def _views(
        self, scopes: Sequence[Scope], identities: Sequence[ManagedPerson],
    ) -> list[tuple[CheckResult, ...]]:
        """For each room, who may view it: an unresolved sender's verdict, then each identity's."""
        askers = (None, *(identity.person_id for identity in identities))
        verdicts = iter(await self._authority.check_many(tuple(
            AccessQuestion(scope, asker, Action.VIEW) for scope in scopes for asker in askers)))
        return [tuple(next(verdicts) for _ in askers) for _ in scopes]

    async def audiences(
        self, rooms: Sequence[tuple[str, str]],
    ) -> tuple[frozenset[str] | None, ...]:
        """The people each `(platform, conversation id)` room is for by name; None where anyone
        may look or somebody listed is nobody she knows. Raises when that cannot be told."""
        if self._persons is not None:
            held = (cast(Policy, self._policy).conversation(*room) for room in rooms)
            return tuple(frozenset() if c is None else c.persons for c in held)
        scopes = [Scope(ScopeKind.ROOM, room_scope_id(*room)) for room in rooms]
        unnamed = await rooms_with_unnamed(self._bindings, self._topology, scopes)
        identities = await self._bindings.persons()
        views = await self._views(scopes, identities)
        if any(v.verdict is Verdict.UNAVAILABLE for view in views for v in view):
            raise AccessUnreadError("room access could not be checked")
        return tuple(None if anyone.allowed or scope in unnamed else frozenset(
            i.person_id for i, v in zip(identities, known, strict=True) if v.allowed)
            for scope, (anyone, *known) in zip(scopes, views, strict=True))

    async def lineage_snapshot(self, scopes: tuple[Scope, ...]) -> LineageSnapshot:
        """A read waits for no writer: no managed mutation lock is held. The grant store keeps
        an answer only if no grant write overlapped it, else every verdict is unavailable and
        each room's members are `None` (deny)."""
        accounts = self._presence_accounts
        circles = {} if accounts is None else await accounts.circles_or_none()
        identities = await self._bindings.persons()
        # A portal room is asked nothing: its people are its holder alone. The lists come before
        # the people, because one that is just taken over lowers its count last.
        asked = tuple(s for s in scopes if split_room_scope_id(s.id)[0] != PORTAL)
        listed_unnamed = await rooms_with_unnamed(self._bindings, self._topology, asked)
        views = iter(await self._views(asked, identities))
        standings = await self._bindings.standings_of([i.person_id for i in identities])
        aliases = {former: standing.identity_ids[0]
                   for standing in standings.values() for former in standing.identity_ids[1:]}
        rosters = await self._bindings.rosters_of(asked)
        # A room's audience is everyone allowed to view it, on its member list or not.
        members: dict[str, frozenset[str] | None] = {}
        present: dict[str, frozenset[str]] = {}
        active = {identity.person_id for identity in identities}
        unknown = False
        for scope in scopes:
            if scope not in asked:
                person = split_room_scope_id(scope.id)[1]
                holder = aliases.get(person, person)
                members[scope.id] = present[scope.id] = frozenset({holder} & active)
                continue
            unresolved, *known = next(views)
            unread = any(v.verdict is Verdict.UNAVAILABLE for v in (unresolved, *known))
            unknown = unknown or unread
            members[scope.id] = None if unresolved.allowed or unread else frozenset(
                i.person_id for i, v in zip(identities, known, strict=True) if v.allowed)
            present[scope.id] = (members[scope.id] or frozenset()) & {
                aliases.get(row.person_id, row.person_id)
                for row in rosters[scope]}
        unnamed = frozenset(s.id for s in listed_unnamed if members[s.id] is not None)
        return LineageSnapshot(
            {**members, **dict.fromkeys(unnamed)}, present,
            tuple(p for p in (circles or {}).values() if p), aliases, unknown, unnamed,
            circles_unread=circles is None)
