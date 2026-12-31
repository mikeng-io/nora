"""Check before resolving unique room images to hashes, then recheck so stored bytes match the
verdict. Checker failure is unavailable. Reject images without room provenance and revisions from
other rooms. Who may read is asked for each read, so whoever left reads nothing; a revision keeps
what its pass looked into, and is refused where a reader may not know it."""

from __future__ import annotations

import copy
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import Any, Literal, TypeVar, cast
from uuid import UUID, uuid4

from nora.agent.egress import internal_span, text_fragments
from nora.agent.security import PlaceLocator
from nora.app.documents_media import document_places, ground_maps, resolve_media
from nora.documents import catalog_prompt
from nora.documents.check import Checked, Finding, check_document, marks_apart
from nora.documents.drawn import as_drawn
from nora.domain.documents import (
    DOCUMENT_STATES,
    DocumentAuthority,
    DocumentReaders,
    DocumentState,
    DocumentStore,
    RevisionIn,
    StoredDocument,
    handle_of,
    is_handle,
    joined_sources,
)
from nora.domain.lineage import Lineage, room_key
from nora.domain.ports import MediaObjectStore, RecordStore
from nora.domain.quote_window import nothing_closed
from nora.memory import ActAuthority, EffectRecorder, Outcome, looked_into, note_sources
from nora.policy import Policy

log = logging.getLogger(__name__)

_HANDLE_TRIES = 5
_NOT_CHECKED = "Who is asking could not be checked right now, so nothing was changed."


def _wall_ms() -> int:
    return int(time.time() * 1000)


@dataclass(frozen=True, slots=True)
class PublishResult:
    """`ok` carries the id, revision and portal path. `refused` carries findings the
    model can act on. `conflict` means someone revised the document a moment ago.
    `unavailable` means nothing is known to have been stored; say so, never "done"."""

    status: Literal["ok", "refused", "conflict", "unavailable"]
    document_id: UUID | None = None
    revision: int = 0
    url: str = ""
    findings: tuple[Finding, ...] = ()
    note: str = ""


@dataclass(frozen=True, slots=True)
class ReadResult:
    """A document as its room sees it: the current revision and its spec, so a model
    can apply a change to what is stored. `refused` with `no_such_document` is the one
    answer for an unknown id and for a document made in another room."""

    status: Literal["ok", "refused", "unavailable"]
    document_id: UUID | None = None
    revision: int = 0
    title: str = ""
    spec: dict[str, Any] | None = None
    url: str = ""
    findings: tuple[Finding, ...] = ()
    note: str = ""
    state: str = "active"


@dataclass(frozen=True, slots=True)
class StateResult:
    """Report old and current state on success. An unchanged state needs no write. A refusal
    carries a finding; unavailable means nothing is known to have changed."""

    status: Literal["ok", "refused", "unavailable"]
    document_id: UUID | None = None
    state: str = ""
    previous: str = ""
    changed: bool = False
    title: str = ""
    url: str = ""
    findings: tuple[Finding, ...] = ()
    note: str = ""


def room_label(policy: Policy, platform: str, conversation_id: str) -> str:
    """Return the policy label or an empty string when no allowed room matches."""
    for convo in policy.rooms():
        if convo.platform == platform and conversation_id in convo.ids:
            return convo.label
    return ""


def primary_room(policy: Policy, platform: str, conversation_id: str) -> str:
    """Return the id a room is registered under, given any of its ids; one that no allowed room
    has is its own."""
    for convo in policy.rooms():
        if convo.platform == platform and conversation_id in convo.ids:
            return convo.primary_id or min(convo.ids)
    return conversation_id


_T = TypeVar("_T")


class DocumentService:
    def __init__(
        self,
        *,
        store: DocumentStore,
        records: RecordStore,
        media: MediaObjectStore,
        media_window: int,
        readers: DocumentReaders,
        room_ids: Callable[[str, str], frozenset[str]],
        is_person: Callable[[str], Awaitable[bool]],
        new_id: Callable[[], UUID] = uuid4,
        now_ms: Callable[[], int] = _wall_ms,
        public_url: str = "",
        place_locator: PlaceLocator | None = None,
        content_checks: bool = True,
        autonomous_screen: Callable[[str], str | None] | None = None,
        writes: EffectRecorder | None = None,
        room_unit: Callable[[str, str], str | None] | None = None,
    ) -> None:
        self._autonomous_screen = autonomous_screen
        self._content_checks = content_checks
        self._store = store
        self._writes = writes
        self._room_unit = room_unit
        self._readers = readers
        self._records = records
        self._media = media
        self._window = media_window
        # Every id a room answers to (`Conversation.ids`): a room that answers to two ids
        # is one room, for reading its pictures and for revising its own document.
        self._room_ids = room_ids
        # Whether `person_id` is a resolved, known person. `created_by` decides who may
        # read a document in a room that names nobody, so a raw platform id that
        # happens to equal a real person id must never reach it.
        self._is_person = is_person
        self._new_id = new_id
        self._now_ms = now_ms
        # Empty means no link is ever built (`[documents] public_url`).
        self._public_url = public_url.rstrip("/")
        # Looks a named place up for a `Map`. `None` while `[route]` is
        # off, and then a document with a Map is `unavailable`, never stored without one.
        self._place_locator = place_locator
        #: Which lines of a room are closed to somebody there, set once that can be told.
        self.closed: Callable[[str, str], Awaitable[frozenset[int]]] = nothing_closed

    # ------------------------------------------------------------------ media
    @property
    def link_base(self) -> str:
        """The public origin a document link is built under; `""` while none is configured."""
        return self._public_url

    async def _target_problem(
        self,
        platform: str,
        conversation_id: str,
        document_id: UUID | None,
        base_revision: int | None,
        person_id: str | DocumentAuthority,
    ) -> PublishResult | None:
        """Recheck target eligibility at write time to catch races after preflight."""
        if document_id is None:
            return None
        try:
            current = await self._store.get(document_id=document_id)
            open_here = current is not None and (await self._readers.in_room(
                platform, conversation_id, person_id)).may_read(current.summary)
        except Exception as exc:  # noqa: BLE001 - the write reports a store or authority that is down
            log.warning("document target preflight failed: %s", type(exc).__name__)
            return None
        here = self._room_ids(platform, conversation_id) | {conversation_id}
        if (
            current is None
            or current.summary.platform != platform
            or current.summary.conversation_id not in here
            or not open_here
        ):
            return _no_such_document()
        if current.summary.state != "active":
            return _not_active(current.summary.state)
        if current.summary.revision != base_revision:
            return PublishResult(
                "conflict", document_id=document_id, revision=current.summary.revision,
                note=(
                    f"This document is at revision {current.summary.revision}, not "
                    f"{base_revision}. Read it again before deciding whether to revise."
                ),
            )
        return None

    # ------------------------------------------------------------ catalog, read
    def catalog(self) -> str:
        """The catalog prompt the checker's schema was generated with: the components, the
        limits and the rules for writing one, so a model that has not seen them learns them
        from the tool."""
        return catalog_prompt()

    async def _in_room(
        self,
        *,
        platform: str,
        conversation_id: str,
        document_id: UUID | None,
        handle: str,
        person_id: str | DocumentAuthority | None,
    ) -> StoredDocument | None:
        """The one open here by id or unique handle, else None; raises where nobody could tell."""
        here = self._room_ids(platform, conversation_id) | {conversation_id}
        reader = await self._readers.in_room(platform, conversation_id, person_id)
        if (isinstance(person_id, DocumentAuthority) and person_id.read_only
                and (platform, conversation_id) not in reader.places):
            raise PermissionError("Shared document authority is unavailable")
        current: StoredDocument | None = None
        if document_id is not None:
            current = await self._store.get(document_id=document_id)
        elif is_handle(handle):
            mine = [
                d
                for d in await self._store.find_by_handle(handle=handle)
                if d.summary.platform == platform and d.summary.conversation_id in here
                and reader.may_read(d.summary)
            ]
            current = mine[0] if len(mine) == 1 else None  # two is never picked
        if (
            current is None
            or current.summary.platform != platform
            or current.summary.conversation_id not in here
            or not reader.may_read(current.summary)
        ):
            return None
        if (isinstance(person_id, DocumentAuthority) and person_id.as_of_ms is not None
            and not current.written_by.startswith(f"cognition:{person_id.session_id};")):
            history = await self._store.history(document_id=current.summary.id)
            candidates = [h for h in history
                          if int(h.recorded_at.timestamp() * 1000) <= person_id.as_of_ms]
            if not candidates:
                return None
            head = max(candidates, key=lambda h: h.revision)
            revision = await self._store.revision(document_id=current.summary.id,
                                                  revision=head.revision)
            if revision is None:
                return None
            current = replace(current, summary=replace(current.summary,
                title=revision.title, revision=revision.revision, updated_at=revision.recorded_at),
                spec=revision.spec, text=revision.text, sha256=revision.sha256,
                media=revision.media, written_by=revision.written_by)
        if isinstance(person_id, DocumentAuthority):
            from nora.agent.egress import scan_reply

            if any(scan_reply(said, content_checks=self._content_checks) or (
                self._autonomous_screen and self._autonomous_screen(said)
            ) for said in (current.text, marks_apart(current.spec))):
                return None
        room = (current.summary.platform, current.summary.conversation_id)
        note_sources(Lineage.from_json(joined_sources(room, *current.summary.sources)))
        return current

    async def read(
        self,
        *,
        platform: str,
        conversation_id: str,
        document_id: UUID | None = None,
        handle: str = "",
        person_id: str | DocumentAuthority | None = None,
    ) -> ReadResult:
        """Return the readable current revision. Unknown, ambiguous, foreign, unauthorized and
        deleted documents all yield no_such_document."""
        try:
            current = await self._in_room(
                platform=platform, conversation_id=conversation_id,
                document_id=document_id, handle=handle, person_id=person_id,
            )
        except Exception as exc:  # noqa: BLE001 - a store that is down is `unavailable`
            log.warning("document read failed: %s", type(exc).__name__)
            return ReadResult("unavailable", note="The document could not be read right now.")
        if current is None or current.summary.state == "deleted" or (
            isinstance(person_id, DocumentAuthority) and current.summary.state != "active"
        ):
            # gone from every read; `set_state` restores
            return ReadResult("refused", findings=_no_such_document().findings)
        return ReadResult(
            "ok",
            document_id=current.summary.id,
            revision=current.summary.revision,
            title=current.summary.title,
            spec=current.spec,
            url=self._link(current.summary.id),
            state=current.summary.state,
        )

    async def _known(self, person_id: str) -> bool | None:
        """Whether this is a known person's id; None when that cannot be told."""
        try:
            return await self._is_person(person_id)
        except Exception as exc:  # noqa: BLE001 - an authority that is down is `unavailable`
            log.error("document person check failed: %s", type(exc).__name__)
            return None

    async def _turned_away(self, person_id: str) -> PublishResult | None:
        """Why this id may not publish, or None for a known person."""
        known = await self._known(person_id)
        if known is None:
            return PublishResult("unavailable", note=_NOT_CHECKED)
        return None if known else PublishResult("refused", findings=(
            Finding("", "unknown_person", "only a known member can publish a document"),))

    async def set_state(
        self,
        *,
        platform: str,
        conversation_id: str,
        person_id: str,
        document_id: UUID | None = None,
        state: str,
        handle: str = "",
    ) -> StateResult:
        """Resolve all states so deleted documents can be restored. Treat ambiguous and foreign
        handles exactly like unknown IDs."""
        known = not isinstance(person_id, DocumentAuthority) and await self._known(person_id)
        if known is None:
            return StateResult("unavailable", note=_NOT_CHECKED)
        if not known:
            return StateResult(
                "refused",
                findings=(Finding("", "unknown_person", "only a known member can do that"),),
            )
        if state not in DOCUMENT_STATES:
            return StateResult(
                "refused",
                findings=(
                    Finding("", "bad_state", "state must be one of " + ", ".join(DOCUMENT_STATES)),
                ),
            )
        wanted = cast(DocumentState, state)  # checked against DOCUMENT_STATES just above
        try:
            current = await self._in_room(
                platform=platform, conversation_id=conversation_id,
                document_id=document_id, handle=handle, person_id=person_id,
            )
            if current is None:
                return StateResult("refused", findings=_no_such_document().findings)
            previous = current.summary.state
            target = current.summary.id
            if previous != wanted:
                written = await self._write(
                    target, platform, conversation_id, person_id,
                    lambda: self._store.set_state(
                        document_id=target, state=wanted, set_by=person_id,
                    ),
                    succeeded=bool,
                )
                if not written:
                    return StateResult("refused", findings=_no_such_document().findings)
        except Exception as exc:  # noqa: BLE001 - a store that is down is `unavailable`
            log.warning("document state update failed: %s", type(exc).__name__)
            return StateResult(
                "unavailable", note="The document's state could not be changed right now."
            )
        return StateResult(
            "ok",
            document_id=target,
            state=wanted,
            previous=previous,
            changed=previous != wanted,
            title=current.summary.title,
            url="" if wanted == "deleted" else self._link(target),
        )

    async def _write(
        self, document_id: UUID, platform: str, room: str, person_id: str | None,
        call: Callable[[], Awaitable[_T]], *, succeeded: Callable[[_T], bool] = bool,
    ) -> _T:
        if self._writes is None:
            return await call()
        unit = self._room_unit(platform, room) if self._room_unit is not None else None
        return await self._writes.invoke(
            "document.write", f"document:{document_id}", str(uuid4()),
            ActAuthority(unit, person_id, room=room_key(platform, room)), call,
            judge=lambda result: Outcome("done" if succeeded(result) else "failed"),
        )

    async def _fresh_id(self) -> UUID:
        """An id whose handle no document has in any state, because deleted ones can be restored."""
        candidate = self._new_id()
        for _ in range(_HANDLE_TRIES - 1):
            if not await self._store.find_by_handle(handle=handle_of(candidate)):
                break
            candidate = self._new_id()
        return candidate

    def _link(self, document_id: UUID) -> str:
        """Use a 12-hex handle for egress and return an empty link without a public origin."""
        if not self._public_url:
            return ""
        return f"{self._public_url}/documents/{handle_of(document_id)}"

    def _ok(self, document_id: UUID, revision: int) -> PublishResult:
        return PublishResult(
            "ok", document_id=document_id, revision=revision, url=self._link(document_id)
        )

    async def ground_card(
        self, *, platform: str, conversation_id: str, card: dict[str, Any],
        person_names: frozenset[str] | None, live_addresses: frozenset[str],
    ) -> tuple[dict[str, Any], tuple[str, ...], tuple[Finding, ...]] | None:
        """A checked card with this room's pictures by their hashes and its public places looked
        up, as `publish` grounds a document; None when either could not be read."""
        rewritten, media, findings, down = await resolve_media(
            records=self._records, media=self._media, room_ids=self._room_ids,
            now_ms=self._now_ms, window=self._window, platform=platform,
            conversation_id=conversation_id, document=card, room_unit=self._room_unit,
            closed=self.closed,
        )
        if down or findings:
            return None if down else (card, (), tuple(findings))
        rewritten, findings, down = await ground_maps(
            place_locator=self._place_locator, content_checks=self._content_checks,
            document=rewritten, person_names=person_names, live_addresses=live_addresses,
        )
        return None if down else (rewritten, media, tuple(findings))

    # ---------------------------------------------------------------- publish
    async def _autonomous_revise(
        self, *, platform: str, conversation_id: str, person_id: DocumentAuthority,
        raw: bytes | str | dict[str, Any], document_id: UUID | None,
        base_revision: int | None,
    ) -> PublishResult | tuple[dict[str, Any], str]:
        """Apply cited replacements to the stored spec and return authorship for persistence."""
        if person_id.read_only:
            return PublishResult("refused", note="Historical sessions cannot revise documents.")
        if (
            document_id is None
            or not person_id.evidence
            or (platform, conversation_id) not in (await self._readers.in_room(
                platform, conversation_id, person_id)).places
        ):
            return _no_such_document()
        current = await self._in_room(
            platform=platform,
            conversation_id=conversation_id,
            document_id=document_id,
            handle="",
            person_id=person_id,
        )
        if current is None or current.summary.state != "active":
            return _no_such_document()
        if base_revision != current.summary.revision:
            return PublishResult("conflict", note="The revision changed; nothing was updated.")
        if not isinstance(raw, dict) or set(raw) != {"changes"}:
            return PublishResult(
                "refused", note="Autonomous revisions require cited replacements."
            )
        changes = raw["changes"]
        if not isinstance(changes, list) or not changes:
            return PublishResult("refused", note="No supported replacement was supplied.")
        revised = copy.deepcopy(current.spec)
        sources = {n: (p, c, text) for n, p, c, text in person_id.evidence}
        cited = set()
        for change in changes:
            if not isinstance(change, dict) or set(change) != {"path", "old", "new", "sources"}:
                return PublishResult(
                    "refused", note="Each replacement needs its path and sources."
                )
            path, old, new = change["path"], change["old"], change["new"]
            ids = change["sources"]
            if (
                not isinstance(path, str)
                or not path.startswith("/")
                or not isinstance(old, str)
                or not old
                or not isinstance(new, str)
                or not new
                or not isinstance(ids, list)
                or not ids
                or any(type(n) is not int or n not in sources for n in ids)
            ):
                return PublishResult("refused", note="The replacement lacks shown evidence.")
            here = self._room_ids(platform, conversation_id) | {conversation_id}
            if any(sources[n][0] != platform or sources[n][1] not in here for n in ids):
                return PublishResult(
                    "refused", note="The evidence is outside this document's room."
                )
            if not any(new == sources[n][2].strip() for n in ids):
                return PublishResult(
                    "refused", note="The replacement must quote its shown evidence."
                )
            try:
                parts = [x.replace("~1", "/").replace("~0", "~") for x in path[1:].split("/")]
                node = revised
                for part in parts[:-1]:
                    node = node[int(part)] if isinstance(node, list) else node[part]
                key = int(parts[-1]) if isinstance(node, list) else parts[-1]
                value = node[key]
                if not isinstance(value, str) or value.count(old) != 1:
                    raise ValueError("replacement target changed")
                node[key] = value.replace(old, new, 1)
            except (KeyError, IndexError, TypeError, ValueError):
                return PublishResult("refused", note="The replacement target does not match.")
            cited.update(ids)
        return revised, f"cognition:{person_id.session_id};sources:" + ",".join(
            map(str, sorted(cited))
        )

    async def _revision_target(
        self, platform: str, conversation_id: str, document_id: UUID,
        base_revision: int | None, person_id: str | DocumentAuthority,
    ) -> StoredDocument | PublishResult:
        """The stored document a revision lands on, or the refusal/conflict to answer."""
        current = await self._store.get(document_id=document_id)
        # A document in another room is answered exactly like one that does not exist:
        # a model in room B must not learn that an id is a document in room A (the read
        # API never distinguishes them either).
        here = self._room_ids(platform, conversation_id) | {conversation_id}
        if (
            current is None
            or current.summary.platform != platform
            or current.summary.conversation_id not in here
            or not (await self._readers.in_room(
                platform, conversation_id, person_id)).may_read(current.summary)
        ):
            return _no_such_document()
        if current.summary.state != "active":
            return _not_active(current.summary.state)
        if current.summary.revision != base_revision:
            return PublishResult(
                "conflict", document_id=document_id, revision=current.summary.revision,
                note=(
                    f"This document is at revision {current.summary.revision}, not "
                    f"{base_revision}. Read it again before deciding whether to revise."
                ),
            )
        return current

    @staticmethod
    def _sources(platform: str, conversation_id: str, *before: Any) -> list[Any]:
        """What a new revision is made from: all this pass looked into, and what it changes."""
        seen = looked_into()
        return joined_sources(
            (platform, conversation_id), None if seen is None else seen.to_json(), *before)

    async def _persist(
        self,
        *,
        platform: str,
        conversation_id: str,
        person_id: str | DocumentAuthority,
        document_id: UUID | None,
        base_revision: int | None,
        revision: RevisionIn,
    ) -> PublishResult:
        """Create or revise the document and map store failures to unavailable."""
        try:
            if document_id is None:
                if not isinstance(person_id, str):
                    return _no_such_document()
                revision = replace(revision, sources=self._sources(platform, conversation_id))
                if not await self._readers.cleared(
                        platform, conversation_id, person_id, None, revision.sources):
                    return _closed_to_a_reader()
                new_id = await self._fresh_id()
                made = await self._write(
                    new_id, platform, conversation_id, person_id,
                    lambda: self._store.create(
                        document_id=new_id, platform=platform, conversation_id=conversation_id,
                        created_by=person_id, revision=revision,
                    ),
                )
                return self._ok(made.summary.id, made.summary.revision)
            current = await self._revision_target(
                platform, conversation_id, document_id, base_revision, person_id
            )
            if isinstance(current, PublishResult):
                return current
            revision = replace(revision, sources=self._sources(
                platform, conversation_id, current.summary.sources[-1]))
            if not await self._readers.cleared(
                    platform, conversation_id, person_id, current.summary, revision.sources):
                return _closed_to_a_reader()
            stored = await self._write(
                document_id, platform, conversation_id,
                person_id if isinstance(person_id, str) else None,
                lambda: self._store.add_revision(
                    document_id=document_id, base_revision=current.summary.revision,
                    revision=revision,
                ),
                succeeded=lambda result: result.status == "ok",
            )
        except Exception as exc:  # noqa: BLE001 - a store that is down is `unavailable`
            log.warning("document save failed: %s", type(exc).__name__)
            return PublishResult(
                "unavailable", note="The document could not be saved; nothing was stored."
            )
        if stored.status == "conflict":
            return PublishResult(
                "conflict",
                document_id=document_id,
                note="Someone revised this document a moment ago. Read it again and publish again.",
            )
        if stored.status == "not_active":
            # Archived or deleted between the read above and the write.
            return _not_active("no longer active")
        if stored.status == "not_found" or stored.document is None:
            return _no_such_document()
        return self._ok(document_id, stored.document.summary.revision)

    async def publish(
        self,
        *,
        platform: str,
        conversation_id: str,
        person_id: str | DocumentAuthority,
        raw: bytes | str | dict[str, Any],
        written_by: str,
        document_id: UUID | None = None,
        base_revision: int | None = None,
        person_names: frozenset[str] | None = None,
        live_addresses: frozenset[str] | None = None,
    ) -> PublishResult:
        if isinstance(person_id, DocumentAuthority):
            outcome = await self._autonomous_revise(
                platform=platform, conversation_id=conversation_id,
                person_id=person_id, raw=raw, document_id=document_id,
                base_revision=base_revision,
            )
            if isinstance(outcome, PublishResult):
                return outcome
            raw, written_by = outcome
        if isinstance(person_id, str) and (away := await self._turned_away(person_id)):
            return away
        if document_id is not None and base_revision is None:
            return PublishResult(
                "refused",
                findings=(
                    Finding(
                        "",
                        "base_revision_required",
                        "say which revision you started from: the `revision` of the document "
                        "you read",
                    ),
                ),
            )
        checked = check_document(raw)
        if checked.status == "error":
            return PublishResult(
                "unavailable", note="The document could not be checked, so it was not saved."
            )
        if not checked.ok or checked.document is None:
            return PublishResult("refused", findings=checked.findings)
        said = "\n".join(text_fragments(checked.document))
        if any(map(internal_span, dict.fromkeys(
                (checked.text, marks_apart(checked.document), said, as_drawn(said))))):
            finding = Finding("", "internal_exposure", "Remove the quoted internal material.")
            return PublishResult("refused", findings=(finding,))

        rewritten, media, findings, down = await resolve_media(
            records=self._records, media=self._media, room_ids=self._room_ids,
            now_ms=self._now_ms, window=self._window, platform=platform, closed=self.closed,
            conversation_id=conversation_id, document=checked.document, room_unit=self._room_unit,
        )
        if down:
            return PublishResult(
                "unavailable", note="The room's pictures could not be read, so nothing was saved."
            )
        if findings:
            return PublishResult("refused", findings=tuple(findings))
        if document_places(rewritten):
            early = await self._target_problem(
                platform, conversation_id, document_id, base_revision, person_id)
            if early is not None:
                return early
        rewritten, findings, down = await ground_maps(
            place_locator=self._place_locator, content_checks=self._content_checks,
            document=rewritten, person_names=person_names, live_addresses=live_addresses,
        )
        if down:
            return PublishResult(
                "unavailable", note="The places could not be looked up, so nothing was saved."
            )
        if findings:
            return PublishResult("refused", findings=tuple(findings))
        final: Checked = check_document(rewritten)
        # Grounding can add enough data to exceed the document limits.
        if final.status == "refused":
            return PublishResult("refused", findings=final.findings)
        if not final.ok or final.document is None:
            return PublishResult(
                "unavailable", note="The document could not be re-checked, so it was not saved."
            )
        revision = RevisionIn(
            title=final.title,
            spec=final.document,
            text=final.text,
            sha256=final.sha256,
            media=media,
            written_by=written_by,
        )
        return await self._persist(
            platform=platform,
            conversation_id=conversation_id,
            person_id=person_id,
            document_id=document_id,
            base_revision=base_revision,
            revision=revision,
        )


def _no_such_document() -> PublishResult:
    return PublishResult(
        "refused",
        findings=(Finding("", "no_such_document", "no document with that id in this room"),),
    )


def _closed_to_a_reader() -> PublishResult:
    return PublishResult("refused", findings=(Finding(
        "", "closed_to_a_reader",
        "somebody who may read this document may not know everything it was made from"),))


def _not_active(state: str) -> PublishResult:
    return PublishResult(
        "refused",
        findings=(
            Finding(
                "",
                "document_not_active",
                f"this document is {state}; restore it (state active) before revising it",
            ),
        ),
    )


__all__ = [
    "DocumentService",
    "PublishResult",
    "ReadResult",
    "StateResult",
    "primary_room",
    "room_label",
]
