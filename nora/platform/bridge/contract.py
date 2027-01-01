"""The `platform` contract, declared once for every bridge (docs/design/api/contracts.md): what each
collection and operation says, and the routes a bridge serves them by. A bridge in another language
is written from the document these types make, `nora/web/contract/platform.json`."""

from __future__ import annotations

import functools
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal, Protocol, get_args

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from nora.domain.api import (
    CallerKind,
    ContractName,
    InvalidQueryError,
    OperationOutcome,
    Page,
    Read,
    ReadOutcome,
    ReadRequest,
    Scope,
    ScopeKind,
    decode_cursor,
    encode_cursor,
)
from nora.domain.operation_records import Effect, OperationRecords
from nora.domain.polls import LIMITS
from nora.domain.utf16 import utf16_len
from nora.web.v1 import (
    BlobRef,
    BlobRoute,
    BlobUpload,
    CollectionRoute,
    OperationKindSpec,
    OperationRoute,
    RoomRef,
)
from nora.web.v1.blobs import BlobHandler
from nora.web.v1.uploads import UploadHandler

#: The parts of a bridge's own health (docs/design/platform/liveness.md).
SESSION, SIGN_IN, CAPTURE, HAND_OVER = "session", "sign-in", "capture", "hand-over"
SERVICES = frozenset({CallerKind.SERVICE})
#: The most of an operation's body, as a preview may carry a small picture of its own.
MAX_OPERATION_BYTES = 1024 * 1024
#: The largest file a bridge is asked to hold for a send.
MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_MEMBERS_PAGE = 1000
#: How many accounts one question about activity names.
MAX_ASKED_ACCOUNTS = 100
#: Files in one message: Discord takes no more (its error 30015), and Nora's own work keeps to it.
MAX_ATTACHMENTS = 10
#: Names, or styles, in one text: as many of the shortest, `@x`, as Discord's longest text holds.
MAX_TEXT_MARKS = 1000
MAX_POLL_OPTIONS = max(limits.max_options for limits in LIMITS.values())
#: Bytes in custody are told apart by whoever reads them.
FILE_MEDIA_TYPE = "application/octet-stream"
#: The reason of a send the platform refused for coming too soon.
RATE_LIMITED = "rate_limited"
_MESSAGE_ID_CHARS = 256
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_SCOPE = Scope(kind=ScopeKind.INSTALLATION)

Id = Annotated[str, StringConstraints(min_length=1, max_length=128)]
MessageId = Annotated[str, StringConstraints(min_length=1, max_length=_MESSAGE_ID_CHARS)]
#: Kept in the record and read back in a path, so it holds nothing that a path or a log may not.
OperationId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._~:-]{1,128}$")]


def milliseconds(at: datetime) -> int:
    """A time as the platforms count it, to the last digit."""
    return (at - _EPOCH) // timedelta(milliseconds=1)


def moment(ms: int) -> datetime:
    """The time a platform gave in milliseconds."""
    return _EPOCH + timedelta(milliseconds=ms)


# What a bridge tells.


class OwnAccountItem(BaseModel):
    """An account of Nora's on the platform."""

    id: str = Field(description="The platform's own word for it, by which it is mentioned.")
    name: str | None = Field(description="What people see it called, null when it cannot be told.")
    accounts: list[str] = Field(description="Every id the platform knows it by, `id` among them.")


class PlatformServer(BaseModel):
    """What a platform groups rooms under, such as a Discord server."""

    id: str
    name: str | None


class PlatformRoomItem(BaseModel):
    """A room, by the platform's own word for it."""

    id: str
    name: str | None = Field(description="Null when it cannot be told.")
    server: PlatformServer | None = Field(
        default=None, description="Null on a platform that has none.")
    category: str | None = Field(
        default=None, description="The heading it stands under on its server, null without one.")
    threads: list[str] = Field(
        default_factory=list, description="The open threads in it that all its members may read.")


class PlatformMemberItem(BaseModel):
    """Somebody in a room. Whoever is told of is told of whole: a list that lacks one is not
    complete, and is no list of who is there."""

    id: str
    name: str | None = Field(description="Null when the platform does not say.")
    names: list[str] = Field(
        default_factory=list, description="Everything they are called there, `name` among it.")
    accounts: list[str] = Field(
        description="Every id by which the platform may name them in a message, `id` among them.")
    bot: bool | None = Field(
        default=None,
        description="Whether it is an application, null when the platform does not say.")
    in_room: bool | None = Field(
        default=None,
        description="Whether they may read the `room` asked of, told only where the list holds "
                    "others too, as the list of a Discord server does.")


class PlatformActivityItem(BaseModel):
    """What an account is doing now, as `kind` asked."""

    id: str
    kind: Literal["online", "in_voice"]
    state: Literal["online", "idle", "dnd", "offline"] | None = Field(
        default=None, description="For `online`; null when the platform says something else.")
    game: str | None = None
    listening: str | None = None
    custom_status: str | None = None
    room: RoomRef | None = Field(
        default=None, description="For `in_voice`: the voice room it is in.")


class _Query(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PlatformRoomsQuery(_Query):
    """One `room`, or every room `within` a server. Exactly one of the two."""

    room: Id | None = None
    within: Id | None = None


class PlatformMembersQuery(_Query):
    """Who may read `room`, or who is `within` a server. Exactly one of the two."""

    room: Id | None = None
    within: Id | None = None


class PlatformActivityQuery(_Query):
    """Who of `people` is online, or in a voice room. One who is left out is in no voice room, or
    unknown to the platform."""

    kind: Literal["online", "in_voice"]
    people: list[Id] = Field(min_length=1, max_length=MAX_ASKED_ACCOUNTS)


# What a bridge is asked to do.


class _Sent(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ActAuthority(_Sent):
    """Whose work this is, which the bridge checks against Nora's records before it does it: a
    turn that still holds its work, a line she wrote down before it was sent, or a sign-in code's
    request."""

    kind: Literal["work", "live_invocation", "otp_challenge"]
    id: Id
    generation: int | None = Field(
        default=None, description="Which claim of the `work` it was, else null.")


class TextMention(_Sent):
    """Somebody named in the text, in UTF-16 code units. It lies inside the text, and no two of
    them share a unit; a send with one that does not is refused whole."""

    start: int = Field(ge=0)
    length: int = Field(ge=1)
    account: Annotated[str, StringConstraints(max_length=128)]
    handle: str | None = None


class TextFormat(_Sent):
    """How a part of the text looks, in UTF-16 code units."""

    start: int
    length: int
    style: Literal["bold", "italic"]


class PagePreview(_Sent):
    """The card of a link in the text, for a platform whose sender makes it."""

    url: str
    title: str
    description: str = ""
    image_data_uri: str | None = None


class AttachedFile(_Sent):
    """A file the bridge holds already: its bytes were sent before, under `key`."""

    key: Id
    name: str
    media_type: str
    animated: bool = Field(
        default=False,
        description="Whether this video is an animation: without sound, and to be played by "
                    "itself, over and over. A platform that cannot show one so refuses the send. "
                    "A GIF is an animation by its type and is not marked.")


class QuotedMessage(_Sent):
    """The message this one answers. `id` is null where the platform has none: there its author
    and the time it was sent name it."""

    id: Annotated[str, StringConstraints(max_length=_MESSAGE_ID_CHARS)] | None = None
    account: Annotated[str, StringConstraints(max_length=128)] = Field(
        description="Who wrote it, by the platform's id; empty when unknown.")
    sent_at: AwareDatetime = Field(description="To the millisecond, as the platform gave it.")


class _Operation(_Sent):
    id: OperationId


class _InRoom(_Operation):
    authority: ActAuthority
    direct: bool = Field(description="Whether the room is between Nora and one person.")
    thread: Id | None = Field(
        default=None, description="The thread or topic in the room, else null.")


class Send(_InRoom):
    """Send a message. One that is longer than the platform allows is sent as several."""

    kind: Literal["send"]
    subject: Id = Field(description="The room, by the platform's own word.")
    text: str
    mentions: list[TextMention] = Field(default_factory=list, max_length=MAX_TEXT_MARKS)
    styles: list[TextFormat] = Field(default_factory=list, max_length=MAX_TEXT_MARKS)
    preview: PagePreview | None = None
    attachments: list[AttachedFile] = Field(default_factory=list, max_length=MAX_ATTACHMENTS)
    quote: QuotedMessage | None = None

    @model_validator(mode="after")
    def _mentions_lie_in_the_text(self) -> Send:
        end, at = 0, utf16_len(self.text)
        for mention in sorted(self.mentions, key=lambda m: m.start):
            if mention.start < end or (end := mention.start + mention.length) > at:
                raise ValueError("a mention lies outside the text, or over another")
        return self


class _OnMessage(_InRoom):
    room: Id
    subject: MessageId | None = Field(
        description="The message, by the platform's own word; null where it has none, and then "
                    "`account` and `sent_at` name it.")
    account: Annotated[str, StringConstraints(max_length=128)] = Field(
        default="", description="Who wrote the message, empty when unknown.")
    sent_at: AwareDatetime | None = Field(
        default=None, description="When the message was sent, to the millisecond.")


class Edit(_OnMessage):
    """Change the text of a message of Nora's."""

    kind: Literal["edit"]
    text: str


class React(_OnMessage):
    """Put Nora's reaction on a message, or take it away."""

    kind: Literal["react"]
    emoji: str
    remove: bool = False


class Withdraw(_OnMessage):
    """Take a message of Nora's back."""

    kind: Literal["withdraw"]


class Poll(_InRoom):
    """Ask the room a question with the platform's own poll."""

    kind: Literal["poll"]
    subject: Id = Field(description="The room, by the platform's own word.")
    question: str
    options: list[str] = Field(max_length=MAX_POLL_OPTIONS)
    multiple: bool = False


class Vote(_InRoom):
    """Cast Nora's vote in a poll, in place of the one before."""

    kind: Literal["vote"]
    room: Id
    subject: Id = Field(description="The poll, as its bridge named it when it was captured.")
    options: list[str] = Field(max_length=MAX_POLL_OPTIONS)


class ShowTyping(_InRoom):
    """Show in the room that Nora is writing."""

    kind: Literal["show_typing"]
    subject: Id = Field(description="The room, by the platform's own word.")


class Relink(_Operation):
    """Link the account again after the platform signed it out. Sending the same one again keeps it
    going and brings each new code; soon after the last time it ends."""

    kind: Literal["relink"]
    first: bool = Field(
        default=False, description="Nora has no account on record there, so that any may be "
        "linked. It counts only while the bridge never had one either.")


class Operate(_Operation):
    """One of the platform's own calls that change a room or a server, from the bridge's table."""

    kind: Literal["operate"]
    authority: ActAuthority
    subject: Id = Field(description="The room or the server it changes.")
    call: str = Field(description="The platform's own name for the call.")
    values: dict[str, str | int | bool | None] = Field(default_factory=dict)


class Linking(BaseModel):
    """How far linking the account again is, while it goes on."""

    state: Literal["starting", "showing", "joining"]
    code: list[str] | None = Field(
        default=None, description="The rows of the code to scan, while it is shown. Never logged.")


class PlatformOperationItem(BaseModel):
    """What became of an operation, on the platform's own answer."""

    id: str
    kind: str
    subject: str | None
    outcome: OperationOutcome
    reason: str | None = Field(
        default=None, description="Why it was not done, or why nobody knows: `rate_limited`, "
                          "`operation_conflict`, `no_such_file`, `other_room` when the message it "
                          "names is of another room, or the kind's own word.")
    recorded_at: datetime
    authority: ActAuthority | None = Field(
        default=None, description="Whose work it was recorded for.")
    messages: list[str] = Field(
        default_factory=list,
        description="The platform's own word for each message it took, in the order they went.")
    sent_at: datetime | None = Field(
        default=None, description="When the platform says it took the first.")
    retry_after_seconds: float | None = Field(
        default=None,
        description="With `rate_limited`: how long the platform asks to wait, if it said.")
    linking: Linking | None = Field(default=None, description="Of a `relink` that is pending.")


KINDS: tuple[type[_Operation], ...] = (
    Send, Edit, React, Withdraw, Poll, Vote, ShowTyping, Relink, Operate)


def _kind_of(operation: type[_Operation]) -> str:
    said: str = get_args(operation.model_fields["kind"].annotation)[0]
    return said


KIND_NAMES: frozenset[str] = frozenset(_kind_of(kind) for kind in KINDS)


# How a bridge serves them.


class NoSuchThingError(LookupError):
    """The platform answered, and has no such room or server."""


class BridgeReads(Protocol):
    """What one platform can be asked. None is unavailable, never «nobody» or «nothing»; a room or
    a server that does not exist raises `NoSuchThingError`."""

    async def own_accounts(self) -> Sequence[OwnAccountItem] | None: ...

    async def rooms(self, query: PlatformRoomsQuery) -> Sequence[PlatformRoomItem] | None: ...

    async def members(self, query: PlatformMembersQuery) -> Sequence[PlatformMemberItem] | None: ...

    async def activity(
        self, query: PlatformActivityQuery,
    ) -> Sequence[PlatformActivityItem] | None: ...


@dataclass(frozen=True)
class BridgeFiles:
    """The bytes a bridge holds: what people sent, and what Nora is about to send."""

    read: BlobHandler
    take: UploadHandler
    max_bytes: int = MAX_FILE_BYTES


def _read(source: str, items: Sequence[Any] | None, *, cursor: str | None = None) -> Read[Any]:
    if items is None:
        return Read(outcome=ReadOutcome.UNAVAILABLE, payload=None, observed_at=datetime.now(UTC),
                    source=source, scope=_SCOPE, failed_sources=(source,), complete=False)
    page = Page(tuple(sorted(items, key=lambda item: item.id)), order="id", next_cursor=cursor)
    return Read(outcome=ReadOutcome.OK, payload=page, observed_at=datetime.now(UTC), source=source,
                scope=_SCOPE)


def _nothing(source: str) -> Read[Any]:
    return Read(outcome=ReadOutcome.NOTHING_FOUND, payload=None, observed_at=datetime.now(UTC),
                source=source, scope=_SCOPE)


def _one_named(query: PlatformRoomsQuery | PlatformMembersQuery) -> None:
    if (query.room is None) == (query.within is None):
        raise InvalidQueryError("name one room, or one server it is within")


def platform_collections(reads: BridgeReads, *, source: str) -> tuple[CollectionRoute[Any], ...]:
    """The collections of the contract. All but Nora's own accounts are asked for by the platform's
    own word, so by a query."""

    async def _own_accounts(_request: ReadRequest) -> Read[Page[OwnAccountItem]]:
        return _read(source, await reads.own_accounts())

    async def _rooms(request: ReadRequest) -> Read[Page[PlatformRoomItem]]:
        _one_named(request.params)
        try:
            return _read(source, await reads.rooms(request.params))
        except NoSuchThingError:
            return _nothing(source)

    async def _members(request: ReadRequest) -> Read[Page[PlatformMemberItem]]:
        _one_named(request.params)
        try:
            found = await reads.members(request.params)
        except NoSuchThingError:
            return _nothing(source)
        if found is None:
            return _read(source, None)
        # A cursor names the last one told, so who joins or leaves between two pages moves nobody.
        after = None if request.cursor is None else str(decode_cursor(request.cursor).get("after"))
        rest = sorted((m for m in found if after is None or m.id > after), key=lambda m: m.id)
        page = rest[:request.limit]
        more = len(rest) > len(page)
        return _read(source, page, cursor=encode_cursor({"after": page[-1].id}) if more else None)

    async def _activity(request: ReadRequest) -> Read[Page[PlatformActivityItem]]:
        return _read(source, await reads.activity(request.params))

    route = functools.partial(CollectionRoute[Any], contract=ContractName.PLATFORM,
                              callers=SERVICES)
    return (
        route(collection="own-accounts", stable_name="own_accounts", item_type=OwnAccountItem,
              summary="List Nora's own accounts on the platform.", list_handler=_own_accounts),
        route(collection="rooms", stable_name="platform_rooms", item_type=PlatformRoomItem,
              summary="List the platform's rooms as it names them.",
              query_body_type=PlatformRoomsQuery, query_handler=_rooms),
        route(collection="members", stable_name="platform_members", item_type=PlatformMemberItem,
              summary="List who is in one room or on one server.", paged=True,
              max_limit=MAX_MEMBERS_PAGE,
              query_body_type=PlatformMembersQuery, query_handler=_members),
        route(collection="activity", stable_name="platform_activity",
              item_type=PlatformActivityItem,
              summary="List who is online or in a voice room.",
              query_body_type=PlatformActivityQuery, query_handler=_activity),
    )


def platform_operations(
    records: OperationRecords, effect: Effect, *, offers: frozenset[str],
) -> OperationRoute:
    """The kinds of the contract, each done once by `effect`. What is not in `offers` is
    unsupported: the document lists it, and nothing is asked of the platform."""
    if unknown := offers - KIND_NAMES:
        raise ValueError(f"{min(unknown)!r} is no kind of the platform contract")
    return OperationRoute(
        contract=ContractName.PLATFORM, stable_name="platform_operations", callers=SERVICES,
        kinds=tuple(OperationKindSpec(_kind_of(kind), kind) for kind in KINDS),
        result_type=PlatformOperationItem, unsupported=KIND_NAMES - offers,
        max_body_bytes=MAX_OPERATION_BYTES, get_handler=records.get,
        submit_handler=functools.partial(records.submit, effect=effect))


def platform_files(files: BridgeFiles) -> BlobRoute:
    """The bytes in a bridge's custody."""
    return BlobRoute(
        contract=ContractName.PLATFORM, stable_name="platform_file", callers=SERVICES,
        media_types=(FILE_MEDIA_TYPE,), handler=files.read,
        upload=BlobUpload(stable_name="platform_upload", callers=SERVICES, item_type=BlobRef,
                          max_bytes=files.max_bytes, handler=files.take))
