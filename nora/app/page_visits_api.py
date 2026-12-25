"""Route declaration for `system` `page-visits`: a page of the web app says how long it took to be
usable, in patterns, numbers and span ids, and it becomes spans where that is switched on."""

from __future__ import annotations

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from nora.domain.api import ContractName
from nora.obs.page_visits import record_page_visit
from nora.web.v1 import ReportRoute

#: Forty requests with long routes take about 9,000 bytes.
_MOST_BYTES = 16_384
_MOST_REQUESTS = 40

Seconds = Annotated[float, Field(ge=0, le=600, allow_inf_nan=False)]
SpanId = Annotated[str, Field(pattern=r"^[0-9a-f]{16}$")]
_CLOSED = ConfigDict(extra="forbid", strict=True)


class PageVisitRequest(BaseModel):
    """One request the page made, by its route in this contract, never by its address."""

    model_config = _CLOSED

    span: SpanId = Field(description="As in the `traceparent` the request was sent with.")
    method: Literal["GET", "POST", "PUT"]
    route: str = Field(max_length=100, pattern=r"^/v1(/([a-z][a-z-]*|\{[a-z_]+\})){1,6}$")
    start_seconds: Seconds
    answered_seconds: Seconds | None = Field(description="When the first of the answer came.")
    end_seconds: Seconds | None = Field(description="When the last of it came.")
    ended: Literal["answered", "failed", "dropped", "open"] = Field(
        description="`dropped` when the page itself no longer wanted the answer, `open` when it "
        "had not come by the end of the visit.")
    status: int | None = Field(ge=100, le=599, description="Null unless it was answered.")

    @model_validator(mode="after")
    def _an_answer_has_its_status(self) -> Self:
        if (self.ended == "answered") != (self.status is not None):
            raise ValueError("status is said of an answered request, and only of one")
        return self


class PageVisitLoad(BaseModel):
    """How the app itself came, when the visit began by opening it."""

    model_config = _CLOSED

    html_seconds: Seconds = Field(description="When the page's HTML had come.")
    script_seconds: Seconds = Field(description="When the app's script ran.")
    paint_seconds: Seconds | None = Field(
        description="When the browser first painted something of it.")


class PageVisit(BaseModel):
    """One visit of a page until it was usable. Every time counts from when it began.
    It has no room for an address, a record's id, a word or a person."""

    model_config = _CLOSED

    page: str = Field(
        max_length=60, pattern=r"^(/|(/\$?[a-z-]+)+)$",
        description="The page's pattern, such as `/people/$id`.")
    release: str = Field(pattern=r"^[0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5}$")
    span: SpanId = Field(description="The visit's own, which this report is sent under.")
    ended: Literal["settled", "left", "late"] = Field(
        description="`settled` once nothing more was asked for, `left` before that, `late` when "
        "it never came to rest.")
    length_seconds: Seconds = Field(
        description="Until the page was usable, or else until it ended.")
    sent_seconds: Seconds = Field(description="When this report was sent.")
    drawn_seconds: Seconds | None = Field(description="When the page's frame was first drawn.")
    load: PageVisitLoad | None
    requests: list[PageVisitRequest] = Field(max_length=_MOST_REQUESTS)
    more: int = Field(ge=0, le=9999, description="How many requests are not listed.")

    @model_validator(mode="after")
    def _each_span_is_one(self) -> Self:
        spans = [self.span, *(request.span for request in self.requests)]
        if len(set(spans)) != len(spans) or "0" * 16 in spans:
            raise ValueError("each span has an id of its own")
        if self.length_seconds > self.sent_seconds:
            raise ValueError("a visit is told of after it ended")
        return self


def page_visits_route(*, enabled: bool) -> ReportRoute:
    """Declare `system` `page-visits`; unless `enabled` each one is let go."""

    def _take(visit: PageVisit) -> None:
        if enabled:
            record_page_visit(visit.model_dump())

    return ReportRoute(
        contract=ContractName.SYSTEM, collection="page-visits", stable_name="page_visits",
        summary="Tell Nora how long a page of the web app took.",
        body_type=PageVisit, take=_take, max_body_bytes=_MOST_BYTES,
        description="How long a page of the web app took to be usable, and each request it made "
        "for that. Whoever runs Nora may have these kept among her traces, without who sent it; "
        "otherwise it is let go. The answer is the same.",
    )
