"""Route declaration for `graph` `holdings` on Nora's v1 API: what Nora holds, over time, and what
a query finds of it."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from typing import Annotated, Any, Literal, cast

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

from nora.domain.api import (
    PEOPLE_AND_MCP,
    ByCaller,
    ContractName,
    InvalidQueryError,
    Page,
    Read,
    ReadRequest,
)
from nora.domain.managed_ports import BindingStore
from nora.domain.sent import SentPictures
from nora.memory.adapters.api import (
    ClaimListParams,
    Pictures,
    SentWith,
    _map_page_read,
    _viewer_id,
    person_ref,
    room_ref,
    sent_with,
    with_pictures,
)
from nora.memory.app.api_reads import (
    DEFAULT_READ_TIMEOUT_SECONDS,
    RoomLabel,
    TextScreen,
    now_utc,
)
from nora.memory.app.holdings import HoldingReads, ShownBefore, ShownHolding, Words
from nora.memory.app.member_reads import MemberAccess, MemberGraph, OutsideGraph
from nora.memory.domain.holdings import (
    MAX_FOUND,
    MAX_HOLDING_IDS,
    MAX_HOLDINGS_PAGE,
    MAX_WINDOW,
    HoldingState,
)
from nora.web.v1 import CollectionRoute, PersonRef, RoomRef, open_to_mcp

HOLDINGS_DESCRIPTION = (
    "What Nora holds, as the signed-in person may see it: what happened and what was counted, "
    "her claims and her intentions; a window "
    "of time newest first (90 days before `until` by default, a year at most), or every open "
    "row with `open=true`, or the words of `ids`. An exchange of one message is told as that "
    "message, and a message that is only a picture as that picture: neither is a row of its "
    "own, a line to it leads to the other, and its id answers with the other. What says "
    "nothing, such as a message that was taken back or a count of no answers, is no row; the "
    "removal itself is one, so that a reader knows words it read before no longer stand. A page "
    "that is not complete and has no "
    "`next_cursor` stopped after many rows not shown to this person; older rows may follow, "
    "and in a window an earlier `until` reads past them. A row carries at most 64 lines and a "
    "page 8,000; past either the page is not complete, and past the page's its later rows may "
    "carry fewer or none. A query, by `words`, by `ids` or both, finds rows and goes out along "
    f"their links, the nearest first, up to `limit` and at most {MAX_FOUND}: what Nora worked out "
    "comes before single items, each row with its words and its `way`. Words find a row only by "
    "what is shown of it. It has no cursor. `limits` says where it stopped: at the `rows` it may "
    "give, at the newest part of a unit too large to `search` whole, at the "
    "`links` it follows of one row or the `lines` it gives of one; what it could not read is in "
    "`failed`."
)


@open_to_mcp("since", "until", "open", "ids")
class HoldingListParams(ClaimListParams):
    """Typed query parameters for `GET /v1/graph/holdings`: a window of the unit's time, by
    default the 90 days before now; or `open=true` for every open row, however old; or `ids`,
    at most 50 of them separated by commas, for their words."""

    since: AwareDatetime | None = None
    until: AwareDatetime | None = None
    open: bool | None = None
    ids: str | None = None

    @model_validator(mode="after")
    def _one_kind_of_read(self) -> HoldingListParams:
        if self.ids is not None and (self.since, self.until, self.open) != (None, None, None):
            raise ValueError("ids take no window")
        if self.open and (self.since is not None or self.until is not None):
            raise ValueError("open takes no window")
        if self.since is not None and self.until is not None and not (
            self.since < self.until and self.until - self.since <= MAX_WINDOW
        ):
            raise ValueError("a window ends after it starts and spans at most a year")
        if self.ids is not None:
            asked = self.ids.split(",")
            if len(asked) > MAX_HOLDING_IDS or any(not key or key != key.strip() for key in asked):
                raise ValueError(f"at most {MAX_HOLDING_IDS} ids, none blank")
        return self


#: The longest text one query looks for.
WORDS_MAX = 500


@open_to_mcp("words", "ids")
class HoldingQuery(ClaimListParams):
    """The body of `POST /v1/graph/queries` for `holdings`: where it starts, in one unit."""

    model_config = ConfigDict(extra="forbid", strict=True)

    words: Annotated[str, Field(max_length=WORDS_MAX)] | None = Field(None, description=(
        "Free text to start from, looked for as it is written, by its words and, where this "
        "installation can, by its meaning. Needed unless `ids` are given."))
    ids: Annotated[list[Annotated[str, Field(min_length=1, max_length=128)]],
                   Field(max_length=MAX_HOLDING_IDS)] | None = Field(None, description=(
        "Rows to start from, by their ids: the answer holds them and what their links lead to, so "
        "a row of one answer, named here, is where the next goes on. One that is not there for "
        "this person is left out. Needed unless `words` are given."))

    @field_validator("words")
    @classmethod
    def _searchable(cls, value: str | None) -> str | None:
        if value is not None and (not value.strip() or "\x00" in value):
            raise ValueError("words must not be blank, nor hold what no stored text can hold")
        return value

    @model_validator(mode="after")
    def _starts_somewhere(self) -> HoldingQuery:
        if self.words is None and not self.ids:
            raise ValueError("a query starts from words, from ids or from both")
        if any(key != key.strip() or "\x00" in key for key in self.ids or ()):
            raise ValueError("no id is blank")
        return self


@open_to_mcp("type", "to")
class HoldingLine(BaseModel):
    """An edge leaving the row, to a row the viewer may see; the other end may lie outside
    the page, or be of a kind this read does not send, and keeps its id."""

    type: Literal["cites", "draws_on", "rests_on", "serves", "closed_by"]
    to: str


class HoldingBefore(BaseModel):
    """What a row said before Nora revised it."""

    text: str
    title: str | None = None
    summary: str | None = None
    due_at: datetime | None = Field(None, description="When an intention was due until then.")
    written_at: datetime | None = Field(None, description="When Nora had written that.")


@open_to_mcp(
    "id", "kind", "form", "what", "at", "by", "people", "room", "state", "reasoning", "confidence",
    "due_at", "lines", "words", "text", "title", "summary", "attribute", "value", "of", "emoji",
    "attached", "replies", "reactions", "ended_at")
class Holding(BaseModel):
    """One row of what Nora holds, as the signed-in person may see it: an item (what was said,
    shared or seen), an aggregate (what code counted or put together), a claim or an
    intention."""

    id: str
    kind: Literal["item", "aggregate", "claim", "intention"]
    form: str | None = Field(None, description=(
        "One word for what the row is. An item: message, media, reaction, edit, removal, page, "
        "post or change. An aggregate: exchange, count or object. A claim's part, or an "
        "intention's form."))
    what: Literal["pinned", "unpinned", "room", "poll", "question"] | None = Field(
        None, description=(
            "Which change or object it is: a message was pinned or unpinned, a room was opened "
            "or named, a poll, or a question Nora put; null for every other form."))
    at: datetime | None = Field(None, description="When it happened: what the list orders by.")
    by: str | None = Field(None, description=(
        "Who said or did an item: the id of a person in `people`, `nora` for her own, "
        "`unnamed` for a person who can no longer be named, and null for no named person: "
        "what came from outside, a platform's report, or Nora's own reaction or removal, "
        "which the store does not mark. Always null for an aggregate, a claim and an "
        "intention."))
    people: list[PersonRef]
    room: RoomRef | None = None
    state: HoldingState | None = Field(None, description=(
        "A claim's or an intention's state; null for an item or an aggregate."))
    reasoning: str | None = None
    confidence: Literal["low", "medium", "high"] | None = Field(
        None, description="A claim's confidence; never sent for an intention.")
    due_at: datetime | None = None
    ended_at: datetime | None = None
    ending: str | None = None
    lines: list[HoldingLine]
    words: Words = Field("not_sent", description=(
        "What `text` holds: `sent`, the words; `not_sent`, words not sent in this answer (a "
        "window or open=true), read them with ids or by id; `direct_room`, what was said in "
        "the reader's own direct room, whose words stay there; `none`, no words to give."))
    text: str | None = Field(
        None, description=(
            "Nora's own sentence, or what was said: a message as it stands now, or a picture's "
            "description. An exchange gives its first message with words, and its `cites` lines "
            "name all of its messages. A reaction, an edit, a pin and a count give the message "
            "they are of, as it stands now; a page where it is, without its query; a post its "
            "caption; a poll or a question what was asked; a room its name."))
    title: str | None = Field(None, description=(
        "What a claim is called, in a few words, and an exchange by the newest live claim that "
        "rests on it or cites it, where the reader may see that. This and the seven after it "
        "are given only with words, and are null where there is nothing to give."))
    summary: str | None = Field(None, description="What a claim says holds now.")
    attribute: str | None = Field(None, description=(
        "Which attribute of its subject a fact states: a word of an open list."))
    value: str | None = Field(None, description="That attribute's value.")
    of: str | None = Field(None, description=(
        "The message, or its picture, a reaction, an edit, a pin or a count is of, where the "
        "reader may see it."))
    emoji: str | None = Field(None, description="What a reaction was.")
    attached: list[SentWith] = Field(default=[], description=(
        "What a message was sent with, or what a `media` row is; for any other row that of the "
        "message its `text` is from. Given only with words."))
    replies: int | None = Field(None, description="How many replies a count found.")
    reactions: int | None = Field(None, description="How many reactions a count found.")
    written_at: datetime | None = Field(None, description=(
        "When Nora wrote a claim or an intention as it stands: `at` is when what it says "
        "happened. Null for an item or an aggregate."))
    before: HoldingBefore | None = Field(None, description=(
        "What a situation or an intention said before its last revision. Given only with words, "
        "and only where the reader may see that version too and it came from nothing but messages, "
        "pictures, talks, beliefs and plans that all still stand as they were said; never for a "
        "fact, a trait or a guess."))


@open_to_mcp("unit", "thread")
class HoldingDetail(Holding):
    """A row with its words, its unit and the address of the thread it anchors or anchored."""

    unit: str
    thread: str | None = None


@open_to_mcp("of", "type", "to")
class HoldingStep(BaseModel):
    """One link on the way to a row, as it is held: `of` cites, is about, draws on, rests on,
    serves or was closed by `to`. A query follows a link either way."""

    of: str
    type: Literal["about", "cites", "draws_on", "rests_on", "serves", "closed_by"]
    to: str


@open_to_mcp("basis", "way")
class FoundHolding(Holding):
    """A row that a query found, with its words, how it is known and the way that led to it. Beside
    what a list holds it may be an entity: a thing that rows are about, such as a place or a
    project, or a person who is no member, as its `form` says; its `text` is what it is called."""

    kind: Literal[  # type: ignore[assignment]  # a query gives one kind more than a list
        "item", "aggregate", "claim", "intention", "entity"]
    confidence: Literal["low", "medium", "high"] | None = Field(
        None, description="Of a claim and of an entity she inferred; never sent for an intention.")
    basis: Literal["observed", "computed", "inferred", "committed"] | None = Field(
        None, description=(
            "How it is known: something that happened was observed, code computed it, Nora "
            "inferred it, or she committed to it."))
    way: list[HoldingStep] = Field(description=(
        "The links from where the query started to this row, in order; empty for a row that was "
        "named, or that the words found. Each row on the way is in this answer too."))


def _fields(shown: ShownHolding, found: Pictures) -> dict[str, Any]:
    return {
        "id": shown.id, "kind": shown.kind, "form": shown.form, "at": shown.at, "by": shown.by,
        "people": [person_ref(p) for p in shown.people],
        "room": room_ref(shown.room),
        "state": shown.state, "reasoning": shown.reasoning, "confidence": shown.confidence,
        "due_at": shown.due_at, "ended_at": shown.ended_at, "ending": shown.ending,
        "lines": [HoldingLine(type=line.type, to=line.to) for line in shown.lines],  # type: ignore[arg-type]
        "words": shown.words, "text": shown.text, "title": shown.names.title,
        "summary": shown.names.summary, "attribute": shown.names.attribute,
        "value": shown.names.value,
        "what": shown.what, "of": shown.of, "emoji": shown.emoji,
        "attached": sent_with(shown.attached, found), "replies": shown.replies,
        "reactions": shown.reactions, "written_at": shown.written_at,
        "before": _was(shown.before),
    }


def _was(before: ShownBefore | None) -> HoldingBefore | None:
    return None if before is None else HoldingBefore(
        text=before.text, title=before.names.title, summary=before.names.summary,
        due_at=before.due_at, written_at=before.written_at)


def _to_item(shown: ShownHolding, found: Pictures) -> Holding:
    return Holding(**_fields(shown, found))


def _to_found(shown: ShownHolding, found: Pictures) -> FoundHolding:
    return FoundHolding(**_fields(shown, found), basis=shown.basis, way=[  # type: ignore[arg-type]
        HoldingStep(of=edge.source, type=edge.type, to=edge.target)  # type: ignore[arg-type]
        for edge in shown.way])


def _to_detail(shown: ShownHolding, found: Pictures) -> HoldingDetail:
    if shown.unit is None:
        raise ValueError("a row read by id names its unit")
    return HoldingDetail(**_fields(shown, found), unit=shown.unit, thread=shown.thread)


def holdings_route(
    *,
    graph: MemberGraph,
    bindings: BindingStore,
    viewer_access: MemberAccess,
    screen: TextScreen,
    room_label: RoomLabel | None = None,
    clock: Callable[[], datetime] = now_utc,
    read_timeout: float = DEFAULT_READ_TIMEOUT_SECONDS,
    pictures: SentPictures | None = None,
) -> CollectionRoute[Holding]:
    """Declare the `graph` `holdings` collection route for a signed-in person; with `pictures`,
    words come with the pictures sent with them, though never to an MCP client."""
    readers = ByCaller(*(HoldingReads(
        graph=held, bindings=bindings, viewer_access=viewer_access, screen=screen,
        room_label=room_label, clock=clock, read_timeout=read_timeout,
    ) for held in (graph, OutsideGraph(graph))))
    shown_pictures = ByCaller(pictures, None)

    async def _list(request: ReadRequest) -> Read[Page[Holding]]:
        params = request.params
        if not isinstance(params, HoldingListParams):
            raise TypeError("list_holdings requires HoldingListParams")
        viewer, limit = _viewer_id(request), request.limit
        reads = readers(request.caller)
        if limit is None:
            raise TypeError("list_holdings requires a page limit")
        if params.ids is not None:
            if request.cursor is not None:
                raise InvalidQueryError("ids take no cursor")
            ids = tuple(dict.fromkeys(params.ids.split(",")))
            result = await reads.list_words(viewer, unit=params.unit, ids=ids)
        elif params.open:
            result = await reads.list_open(
                viewer, unit=params.unit, cursor=request.cursor, limit=limit)
        else:
            result = await reads.list_window(
                viewer, unit=params.unit, since=params.since, until=params.until,
                cursor=request.cursor, limit=limit)
        result, found = await with_pictures(shown_pictures(request.caller), viewer, result, (
            thing for row in (result.payload.items if result.payload else ())
            for thing in row.attached))
        return _map_page_read(result, lambda row: _to_item(row, found))

    async def _query(request: ReadRequest) -> Read[Page[FoundHolding]]:
        params = request.params
        if not isinstance(params, HoldingQuery):
            raise TypeError("query_holdings requires HoldingQuery")
        if request.cursor is not None:
            raise InvalidQueryError("a query takes no cursor: name a row to go on from")
        viewer = _viewer_id(request)
        result = await readers(request.caller).list_found(
            viewer, unit=params.unit, words=params.words,
            ids=tuple(dict.fromkeys(params.ids or ())), limit=request.limit or MAX_FOUND)
        result, found = await with_pictures(shown_pictures(request.caller), viewer, result, (
            thing for row in (result.payload.items if result.payload else ())
            for thing in row.attached))
        return _map_page_read(result, lambda row: _to_found(row, found))

    async def _item(request: ReadRequest) -> Read[HoldingDetail]:
        if request.item_id is None:
            raise TypeError("get_holding requires an item id")
        viewer = _viewer_id(request)
        result = await readers(request.caller).get_holding(viewer, holding_id=request.item_id)
        result, found = await with_pictures(
            shown_pictures(request.caller), viewer, result,
            result.payload.attached if result.payload else ())
        payload = None if result.payload is None else _to_detail(result.payload, found)
        return cast("Read[HoldingDetail]", replace(cast("Any", result), payload=payload))

    return CollectionRoute(
        contract=ContractName.GRAPH,
        collection="holdings",
        stable_name="holdings",
        summary="List what Nora holds, as the caller may see it over time.",
        item_type=Holding,
        callers=PEOPLE_AND_MCP,
        list_handler=_list,
        item_handler=_item,
        detail_type=HoldingDetail,
        query_type=HoldingListParams,
        query_body_type=HoldingQuery,
        query_handler=_query,
        found_type=FoundHolding,
        paged=True,
        max_limit=MAX_HOLDINGS_PAGE,
        description=HOLDINGS_DESCRIPTION,
    )
