"""Build the canonical trial projection from owned trace and SQL evidence."""

from __future__ import annotations

import hashlib
import json
import re
from bisect import bisect_right
from collections import Counter, defaultdict
from collections.abc import Callable, Iterator, Mapping
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from itertools import pairwise
from types import MappingProxyType
from typing import Any
from xml.sax.saxutils import escape as xml_escape

from opentelemetry.trace import SpanContext
from sqlalchemy.ext.asyncio import AsyncEngine

from evals.projection_schema import PARTS, EvidenceItem, Projection
from nora.subject.effects import EffectBoundary, EffectScope, frozen_reads, read_effects
from nora.subject.eval_evidence import EvidenceError, RunEvidence, current
from nora.subject.url_world import LINK_PREVIEW, REPLY_REACTION, WORLD_FETCH, WORLD_UNAVAILABLE

MAX_PROJECTION_BYTES = 256 * 1024
# The rest of the ceiling is available to tool evidence and longer turns.
_PROJECTION_CEILING = 4 * MAX_PROJECTION_BYTES
# A tool loop adds unique context after shared history is factored out.
_ADDITIONAL_TURN_BYTES = 8 * 1024
_MIN_RETAINED_CHARS = 256
_REPLY_DELIVERED = "nora.reply.delivered"
#: A span the subject started was not finished when the window was read.
UNSETTLED_SPANS = "subject spans are unsettled"
SEED_WRITTEN = "seeded"
_STIMULUS = "stimulus.started"
_SETTLED = "stimulus.settled"
_LIFECYCLE = {"call_started", "call_finished", "call_cancelled", "tool_started", "tool_finished"}
_JSON_STRING = re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"')
_REQUEST_BODY = "nora.model.request.body"
_INPUT_EVENTS = {"gen_ai.system.message", "gen_ai.user.message", "gen_ai.assistant.message",
                 "gen_ai.tool.message"}
_INPUT_KEYS = {"gen_ai.input.messages", "gen_ai.system_instructions", "gen_ai.tool.definitions"}
_TOOL_DEFINITION_KEYS = {"gen_ai.tool.json_schema", "gen_ai.tool.description"}
Source = Mapping[str, Any] | EvidenceItem


@dataclass(frozen=True, slots=True)
class TrialProjection(Projection):
    """A projection with a private citation index of the original evidence."""

    _sources: Mapping[str, Source] = field(repr=False, compare=False)

    def resolve(self, citation: str) -> Source:
        """Resolve an emitted id or refuse it."""
        return self._sources[citation]


def _payload(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _subject_window(
    events: list[dict[str, Any]], root: SpanContext, bind: Mapping[str, str | tuple[str, ...]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    trace_id, root_id = f"{root.trace_id:032x}", f"{root.span_id:016x}"
    # The bridge starts each durable attempt in a trace of its own, linked to the
    # producer rather than parented to it; a trace holding a span that carries
    # one of the stimulus's own identities belongs to that stimulus.
    identities = {key: (value,) if isinstance(value, str) else value for key, value in bind.items()}
    linked = [row for row in events if row.get("trace_id") is not None
              and any(row.get("attributes", {}).get(key) in values
                      for key, values in identities.items())]
    bound = {row["trace_id"] for row in linked if row["trace_id"] != trace_id}
    rows = [row for row in events if row.get("trace_id") in bound | {trace_id}]
    started = {row["span_id"]: row for row in rows if row["kind"] == "span_started"}
    finished = {row["span_id"]: row for row in rows if row["kind"] == "span_finished"}
    spans = started | finished
    if not root.is_valid or root_id not in spans:
        raise EvidenceError("trial root is absent from the evidence window")
    children: dict[str, list[str]] = defaultdict(list)
    for span_id, row in spans.items():
        children[row["parent_span_id"]].append(span_id)
    included: set[str] = set()
    # A bound trace enters at its own roots, so a judge span's subtree stays out.
    pending = [root_id, *(row["span_id"] for row in linked if row.get("span_id") in spans),
               *(key for key, row in spans.items()
                 if row["trace_id"] in bound and row["parent_span_id"] not in spans)]
    while pending:
        span_id = pending.pop()
        if span_id in included or spans[span_id]["attributes"].get("nora.model.role") == "judge":
            continue
        included.add(span_id)
        pending.extend(children[span_id])
    if started.keys() & (included - finished.keys() - {root_id}):
        raise EvidenceError(UNSETTLED_SPANS)
    ordered = sorted(
        (row for key, row in finished.items() if key in included),
        key=lambda row: (row["start_time"], (started.get(row["span_id"]) or row)["order"]),
    )
    return ordered, [row for row in rows if row.get("span_id") in included]


def _span_errored(status: str, lifecycle: list[dict[str, Any]], *, is_tool: bool) -> bool:
    retry = False
    for event in lifecycle:
        name, attributes = event["name"], event["attributes"]
        if name == "call_finished" and attributes.get("retry") is True:
            retry = True
            continue
        if attributes.get("error_type") and (is_tool or name != "tool_finished"):
            return True
    return status == "StatusCode.ERROR" and (is_tool or not retry)


def _projection_clock(window: list[dict[str, Any]]) -> Callable[[int], int] | None:
    anchors = sorted((row["time_ns"], row["at_ms"] * 1_000_000) for row in window
                     if row["kind"] in {_STIMULUS, "stimulus.advanced"})
    if not anchors:
        return None
    starts = [wall for wall, _ in anchors]

    def at(wall: int) -> int:
        anchor, semantic = anchors[max(0, bisect_right(starts, wall) - 1)]
        return semantic + wall - anchor

    return at


def _semantic_attributes(
    attributes: dict[str, Any], clock: Callable[[int], int],
) -> dict[str, Any]:
    fields = attributes.copy()
    for key in ("gen_ai.event.start_time", "gen_ai.event.end_time"):
        if isinstance(value := fields.get(key), str):
            wall = datetime.fromisoformat(value)
            fields[key] = datetime.fromtimestamp(
                clock(round(wall.timestamp() * 1_000_000_000)) / 1_000_000_000, UTC,
            ).isoformat()
    return fields


def _span_items(
    spans: list[dict[str, Any]], sources: dict[str, Source],
    clock: Callable[[int], int] | None = None,
) -> tuple[tuple[EvidenceItem, ...], tuple[EvidenceItem, ...]]:
    shown, did = [], []
    captured: set[str] = set()
    wire_requests = False
    for span in spans:
        if span["attributes"].get("gen_ai.operation.name") == "chat":
            items = _shown_items(span, sources)
            shown.extend(items)
            if items:
                captured.add(span["span_id"])
                wire_requests |= any(dict(item.fields).get("type") == "model_request"
                                     for item in items)
    for span in spans:
        attrs, events = span["attributes"], span["events"]
        tool = attrs.get("gen_ai.tool.name")
        model = attrs.get("gen_ai.operation.name") == "chat"
        lifecycle = [event for event in events if event["name"] in _LIFECYCLE]
        if not (model or tool or lifecycle):
            continue
        citation = f"sp:{span['span_id']}"
        sources[citation] = span
        if not tool and (span["span_id"] in captured if model else captured):
            # What a model was shown is the `shown` part; `did` carries what it did.
            attrs = {key: value for key, value in attrs.items() if key not in _INPUT_KEYS}
            events = [{**event, "attributes": {
                key: value for key, value in event["attributes"].items()
                if key not in _INPUT_KEYS and key != _REQUEST_BODY}}
                for event in events if event["name"] not in _INPUT_EVENTS]
        if tool and wire_requests:
            attrs = {key: value for key, value in attrs.items() if key not in _TOOL_DEFINITION_KEYS}
        if model:
            events = _model_events(events)
        elif not tool and wire_requests:
            events = lifecycle
        fields = [("type", "tool" if tool else "model" if model else "call_lifecycle")]
        if tool:
            fields.append(("tool", tool))
        if _span_errored(span["status"], lifecycle, is_tool=bool(tool)):
            fields.append(("status", "error"))
        started, ended = span["start_time"], span["end_time"]
        if clock is not None:
            attrs = _semantic_attributes(attrs, clock)
            events = [{**event, "timestamp": clock(event["timestamp"]),
                       "attributes": _semantic_attributes(event["attributes"], clock)}
                      for event in events]
            started, ended = clock(started), clock(ended)
        did.append(EvidenceItem(citation, _payload({
            "name": span["name"], "attributes": attrs, "events": events,
            "status": span["status"], "start_time": started, "end_time": ended,
        }), tuple(fields)))
    return tuple(shown), tuple(did)


def _model_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep the assembled provider choice once and retain the transport status."""
    if not any(row["name"] == "model_response_choice" for row in events):
        return events
    out = []
    payloads = {"transport_response": "response", "transport_finished": "body"}
    # A stream records one transport_response per chunk; the last carries its status.
    last_chunk = {
        event["attributes"].get("transport_attempt_id"): index
        for index, event in enumerate(events) if event["name"] == "transport_response"
    }
    for index, event in enumerate(events):
        name, attrs = event["name"], event["attributes"]
        if name == "gen_ai.choice":
            continue
        if name == "transport_response" and last_chunk[attrs.get("transport_attempt_id")] != index:
            continue
        if name in payloads and attrs.get("status") == 200:
            attrs = {key: value for key, value in attrs.items() if key != payloads[name]}
        out.append({**event, "attributes": attrs})
    return out


def _shown_items(span: dict[str, Any], sources: dict[str, Source]) -> list[EvidenceItem]:
    inputs = [event["attributes"][_REQUEST_BODY] for event in span["events"]
              if event["name"] == "nora.model.request"]
    fields = (("type", "model_request"),) if inputs else ()
    if not inputs:
        captured = [{key: value for key, value in attributes.items() if key in _INPUT_KEYS}
                    for attributes in [span["attributes"],
                                       *(event["attributes"] for event in span["events"])]]
        inputs = [_payload(item) for item in captured if item]
        inputs += [_payload({"event": event["name"], **event["attributes"]})
                   for event in span["events"] if event["name"] in _INPUT_EVENTS]
    items = []
    for index, text in enumerate(inputs):
        citation = f"sp:{span['span_id']}:shown:{index}"
        sources[citation] = span
        items.append(EvidenceItem(citation, text, fields))
    return items


def _delivery_only_fetches(
    window: list[dict[str, Any]], spans: list[dict[str, Any]],
) -> set[str]:
    delivered = {
        span["span_id"]: event["timestamp"] for span in spans for event in span["events"]
        if event["name"] == _REPLY_DELIVERED
    }
    by_id = {span["span_id"]: span for span in spans}
    last_model_end: dict[str, int] = {}
    delivered_at: dict[str, int] = {}
    for span in spans:
        trace_id = span["trace_id"]
        if span["attributes"].get("gen_ai.operation.name") == "chat":
            last_model_end[trace_id] = max(last_model_end.get(trace_id, 0), span["end_time"])
        if (stamp := delivered.get(span["span_id"])) is not None:
            delivered_at[trace_id] = min(delivered_at.get(trace_id, stamp), stamp)
    delivery_only = set()
    for row in window:
        if row["kind"] != WORLD_UNAVAILABLE or row.get("service") != "url_world":
            continue
        trace_id = row.get("trace_id", "")
        owner = by_id.get(row.get("span_id"), {}).get("parent_span_id")
        # A preview precedes the wire send but contributes only to the card.
        # The optional reaction runs after a confirmed send. Its failure is
        # consumed by the picker, outside the subject's tool-result payload.
        if ((row.get("component") in {LINK_PREVIEW, REPLY_REACTION} and owner in delivered)
                or (trace_id in delivered_at
                and row["time_ns"] > max(delivered_at[trace_id], last_model_end.get(trace_id, 0)))):
            delivery_only.add(row["event_id"])
    return delivery_only


def _boundary_item(
    row: dict[str, Any], sources: dict[str, Source], *, delivery_only: bool = False,
) -> EvidenceItem:
    citation = f"bnd:{row['event_id']}"
    sources[citation] = row
    kind = row["kind"]
    keys: tuple[str, ...] = (("url", "method", "declaration", "attempt") if kind == WORLD_FETCH
                             else ("service", "method", "path", "reason"))
    if kind == WORLD_UNAVAILABLE and "fetch_attempt" in row:
        keys += ("fetch_attempt",)
    fields = []
    for key in keys:
        if not isinstance(row.get(key), str) or not row[key]:
            raise EvidenceError("invalid world boundary evidence")
        fields.append((key, row[key]))
    fields.extend((key, row[key]) for key in ("host", "component", "matched_row") if row.get(key))
    if delivery_only:
        fields.append(("delivery_only", "true"))
    return EvidenceItem(citation, kind, tuple(fields))


def _effect_item(row: dict[str, Any], sources: dict[str, Source]) -> EvidenceItem:
    citation = f"db:{_digest(row['ref'])}"
    sources[citation] = row
    at_ms = int(datetime.fromisoformat(row["at"]).timestamp() * 1000)
    return EvidenceItem(citation, _payload(row), (("type", row["kind"]),), at_ms)


def _seed_item(row: dict[str, Any], sources: dict[str, Source]) -> EvidenceItem:
    citation = f"bnd:{row['event_id']}"
    sources[citation] = row
    fields = tuple((key, row[key]) for key in ("store", "row_id"))
    return EvidenceItem(citation, SEED_WRITTEN, fields, row["at_ms"])


def _settlement_text(row: dict[str, Any]) -> str:
    text = row.get("text")
    return "" if text is None else text


def _settlement(row: dict[str, Any], citation: str) -> EvidenceItem:
    state = row.get("state")
    if state == "errored":
        raise EvidenceError("stimulus errored")
    if state == "unsettled":
        raise EvidenceError("stimulus unsettled")
    if state == "delivered":
        fields = (("type", "delivery"), ("state", state))
    elif state == "silent":
        reason = row.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            raise EvidenceError("settled silence has no reason")
        fields = (("type", "silence"), ("reason", reason))
    elif state == "declined_at_admission":
        fields = (("type", "admission"), ("state", state))
    elif state == "settled":
        fields = (("type", "settlement"), ("state", state))
    else:
        raise EvidenceError("invalid stimulus settlement")
    if row.get("receipt") is None:
        raise EvidenceError("stimulus settlement has no receipt")
    payload = {"receipt": row["receipt"], "text": _settlement_text(row)}
    return EvidenceItem(citation, _payload(payload), fields, row.get("at_ms"))


def _stimuli(
    events: list[dict[str, Any]], sources: dict[str, Source],
) -> tuple[list[EvidenceItem], list[EvidenceItem], EvidenceItem]:
    inputs = []
    outcomes: dict[str, EvidenceItem] = {}
    started: set[str] = set()
    terminals: dict[str, dict[str, Any]] = {}
    last_started = None
    for row in events:
        if row["kind"] not in {_STIMULUS, _SETTLED}:
            continue
        stimulus_id = row["stimulus_id"]
        if row["kind"] == _STIMULUS:
            if stimulus_id in started:
                raise EvidenceError("duplicate stimulus evidence")
            started.add(stimulus_id)
            last_started = stimulus_id
            citation = f"bnd:{row['event_id']}"
            sources[citation] = row
            inputs.append(EvidenceItem(citation, _payload(row["input"]), at_ms=row.get("at_ms")))
        else:
            if stimulus_id not in started or stimulus_id in terminals:
                raise EvidenceError("settlement does not match one started stimulus")
            terminals[stimulus_id] = row
            citation = f"bnd:{row['event_id']}"
            sources[citation] = row
            outcomes[stimulus_id] = _settlement(row, citation)
    if last_started is None or started != terminals.keys():
        raise EvidenceError("stimulus unsettled")
    last = terminals[last_started]
    citation = f"bnd:{last['event_id']}:final"
    sources[citation] = last
    current = outcomes.pop(last_started)
    final = EvidenceItem(citation, _settlement_text(last), at_ms=last.get("at_ms"))
    return inputs, [*outcomes.values(), current], final


def _part_items(projection: Projection, part: str) -> tuple[EvidenceItem, ...]:
    value = getattr(projection, part)
    if isinstance(value, EvidenceItem):
        return (value,)
    return value or ()


def _projection_parts(projection: Projection) -> dict[str, list[dict[str, Any]]]:
    return {part: [asdict(item) for item in _part_items(projection, part)] for part in PARTS}


def projection_size(projection: Projection) -> int:
    return len(_payload(_projection_parts(projection)).encode())


def _json_values(text: str, start: int, closing: str) -> Iterator[tuple[str, int, int, Any]]:
    decoder = json.JSONDecoder()

    def skip(index: int) -> int:
        while text[index] in " \t\r\n":
            index += 1
        return index

    index = skip(start + 1)
    while text[index] != closing:
        key = ""
        if closing == "}":
            key, end = decoder.raw_decode(text, index)
            index = skip(skip(end) + 1)
        value, end = decoder.raw_decode(text, index)
        yield key, index, end, value
        index = skip(end)
        if text[index] == ",":
            index = skip(index + 1)


def _request_components(item: EvidenceItem) -> Iterator[tuple[str, int, int]]:
    """Locate exact repeated JSON values without changing request bytes."""
    text = item.text
    if dict(item.fields).get("type") != "model_request" or not text.startswith("{"):
        return
    try:
        for key, start, end, value in _json_values(text, 0, "}"):
            if key in {"tools", "system", "instructions"}:
                yield key, start, end
            elif key == "messages" and isinstance(value, list):
                for _, first, last, message in _json_values(text, start, "]"):
                    if isinstance(message, dict):
                        yield "message", first, last
    except (IndexError, ValueError) as exc:
        raise EvidenceError("invalid captured model request") from exc


def _failed_tool_components(text: str) -> Iterator[tuple[int, int]]:
    """Locate exact payloads inside failed spans whose occurrence fields differ."""
    for key, start, end, value in _json_values(text, 0, "}"):
        if key == "attributes" and isinstance(value, dict):
            yield start, end
            yield from ((a, b) for _, a, b, _ in _json_values(text, start, "}"))
        if key == "events" and isinstance(value, list):
            for _, event, _, _ in _json_values(text, start, "]"):
                for field, a, b, attrs in _json_values(text, event, "}"):
                    if field == "attributes" and isinstance(attrs, dict):
                        yield a, b
                        yield from ((x, y) for _, x, y, _ in _json_values(text, a, "}"))


def _failed_tool(item: EvidenceItem) -> bool:
    fields = dict(item.fields)
    return fields.get("type") == "tool" and fields.get("status") == "error"


def _catalogue_sections(catalogues: set[str]) -> dict[str, list[tuple[int, int]]]:
    """Group adjacent definitions that always appear together across distinct catalogues."""
    if len(catalogues) < 2:
        return {}
    entries = {
        text: [(start, end, text[start:end]) for _, start, end, _ in _json_values(text, 0, "]")]
        for text in catalogues
    }
    counts = Counter(tool for rows in entries.values() for _, _, tool in rows)
    pairs = Counter((left[2], right[2])
                    for rows in entries.values() for left, right in pairwise(rows))
    sections = {}
    for text, rows in entries.items():
        if not rows:
            continue
        start = rows[0][0]
        ranges = []
        for (_, end, left), (next_start, _, right) in pairwise(rows):
            if pairs[left, right] != counts[left] or counts[left] != counts[right]:
                ranges.append((start, end))
                start = next_start
        ranges.append((start, rows[-1][1]))
        sections[text] = ranges
    return sections


def _string_tokens(text: str) -> Iterator[re.Match[str]]:
    if text.startswith(("{", "[")):
        yield from _JSON_STRING.finditer(text)


def _json_string_contents(text: str) -> str:
    return _payload(text)[1:-1]


def _result_encodings(text: str) -> dict[str, str]:
    once = _json_string_contents(text)
    twice = _json_string_contents(once)
    return {
        "json": once,
        "json_twice": twice,
        "nested_json": _json_string_contents(xml_escape(twice)),
    }


def _tool_result_texts(projection: Projection) -> Iterator[str]:
    for item in projection.did:
        if dict(item.fields).get("type") != "tool":
            continue
        for event in json.loads(item.text)["events"]:
            value = event["attributes"].get("message")
            if (event["name"] != "gen_ai.choice" or not isinstance(value, str)
                    or len(value) <= _MIN_RETAINED_CHARS or not value.startswith("[")):
                continue
            try:
                parts = json.loads(value)
            except json.JSONDecodeError:
                continue
            if isinstance(parts, list):
                for part in parts:
                    if isinstance(part, dict) and isinstance(text := part.get("text"), str):
                        yield text
    for item in projection.shown:
        if dict(item.fields).get("type") != "model_request":
            continue
        for message in json.loads(item.text).get("messages", []):
            if message.get("role") == "tool" and isinstance(text := message.get("content"), str):
                yield text


_ResultRange = tuple[int, int, str, str]


def _result_ranges(projection: Projection) -> dict[str, list[_ResultRange]]:
    """Find exact repeats across the wire, SDK choice and nested encodings."""
    items = (*projection.shown, *projection.did)
    candidates = dict.fromkeys(text for text in _tool_result_texts(projection)
                               if len(text) > _MIN_RETAINED_CHARS)
    ranges: dict[str, list[_ResultRange]] = defaultdict(list)
    for text in candidates:
        hits: dict[tuple[str, int, int], str] = {}
        for codec, encoded in _result_encodings(text).items():
            for item in items:
                start = item.text.find(encoded)
                while start >= 0:
                    end = start + len(encoded)
                    hits.setdefault((item.citation, start, end), codec)
                    start = item.text.find(encoded, end)
        if len(hits) > 1:
            for (citation, start, end), codec in hits.items():
                ranges[citation].append((start, end, text, codec))
    return ranges


def _prefer_result_ranges(
    results: list[_ResultRange], literal: list[tuple[int, int]], text: str,
) -> list[tuple[int, int, str, str | None]]:
    selected: list[_ResultRange] = []
    for match in sorted(results, key=lambda hit: (hit[0], -hit[1])):
        if not selected or selected[-1][1] <= match[0]:
            selected.append(match)
    ranges: list[tuple[int, int, str, str | None]] = list(selected)
    for start, end in literal:
        if not any(start < last and first < end for first, last, *_ in selected):
            ranges.append((start, end, text[start:end], None))
    return sorted(ranges, key=lambda hit: (hit[0], -hit[1]))


def _factor(projection: Projection, sources: dict[str, Source]) -> Projection:
    items = [item for part in PARTS for item in _part_items(projection, part)]
    texts = Counter(item.text for item in items if len(item.text) > 256)
    requests = {item.citation: tuple(_request_components(item)) for item in projection.shown
                if texts[item.text] < 2}
    catalogues = _catalogue_sections({
        item.text[start:end]
        for item in projection.shown for key, start, end in requests.get(item.citation, ())
        if key == "tools" and item.text[start:start + 1] == "[" and end - start > 256
    })
    components: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for item in projection.shown:
        for key, start, end in requests.get(item.citation, ()):
            sections = catalogues.get(item.text[start:end]) if key == "tools" else None
            if sections is None:
                components[item.citation].append((start, end))
            else:
                components[item.citation].extend((start + a, start + b) for a, b in sections)
    for item in projection.did:
        if _failed_tool(item) and texts[item.text] < 2:
            components[item.citation].extend(_failed_tool_components(item.text))
    repeated = Counter(item.text[start:end] for item in items
                       for start, end in components[item.citation] if end - start > 128)
    tokens = Counter(
        match[0] for item in items if texts[item.text] < 2
        for match in _string_tokens(item.text) if len(match[0]) > 256
    )
    references: dict[str, EvidenceItem] = {}
    result_ranges = _result_ranges(projection)

    def retain(text: str, source: EvidenceItem, *, tool_result: bool = False) -> str:
        if text not in references:
            citation = f"ref:{_digest(text)}"
            if citation in sources:
                raise EvidenceError("duplicate projection citation")
            references[text] = EvidenceItem(citation, text, (("type", "retained_text"),))
            sources[citation] = source
        if tool_result and ("source", "tool_result") not in references[text].fields:
            references[text] = replace(references[text], fields=(
                *references[text].fields, ("source", "tool_result")))
        return references[text].citation

    def substitute(item: EvidenceItem) -> EvidenceItem:
        if texts[item.text] > 1:
            ref = retain(item.text, item)
            return replace(item, text="", fields=(*item.fields, ("text_ref", ref)))
        segments: list[str | list[str]] = []
        start = 0
        ranges = [(first, last) for first, last in components[item.citation]
                  if repeated[item.text[first:last]] > (1 if last - first > 256 else 3)]
        ranges.extend(match.span() for match in _string_tokens(item.text) if tokens[match[0]] > 1)
        for first, last, text, codec in _prefer_result_ranges(
                result_ranges.get(item.citation, []), ranges, item.text):
            if first < start:
                continue
            reference = [retain(text, item, tool_result=codec is not None)]
            if codec is not None:
                reference.append(codec)
            segments.extend((item.text[start:first], reference))
            start = last
        if not segments:
            return item
        segments.append(item.text[start:])
        return replace(item, text=_payload(segments),
                       fields=(*item.fields, ("text_encoding", "segments_with_refs")))

    parts: dict[str, Any] = {}
    for part in PARTS:
        value = getattr(projection, part)
        if isinstance(value, EvidenceItem):
            parts[part] = substitute(value)
        elif isinstance(value, tuple):
            parts[part] = tuple(map(substitute, value))
        else:
            parts[part] = value
    parts["earlier"] += tuple(references.values())
    return Projection(**parts)


def _evidence_turns(projection: Projection) -> tuple[int, int]:
    """Return base allowances and extra turns for a non-window stimulus."""
    is_window = False
    closed_passes: set[str] = set()
    for item in (*projection.happened, projection.outcome):
        if item is None or dict(item.fields).get("type") != "settlement":
            continue
        try:
            receipt = json.loads(evidence_text(item, projection)).get("receipt")
        except (EvidenceError, ValueError, AttributeError):
            continue
        if not (isinstance(receipt, dict)
                and isinstance(receipt.get("wakes"), list)
                and isinstance(receipt.get("window_passes"), list)):
            continue
        is_window = True
        listed = {str(p) for p in receipt["window_passes"] if isinstance(p, str) and p}
        closed_passes.update(str(w["pass_id"]) for w in receipt["wakes"]
                             if isinstance(w, dict) and w.get("state") == "closed"
                             and w.get("pass_id") and str(w["pass_id"]) in listed)
    request_spans = {
        item.citation.split(":shown:", 1)[0]
        for item in projection.shown
        if dict(item.fields).get("type") == "model_request"
        and item.citation.startswith("sp:")
        and ":shown:" in item.citation
    }
    models = {item.citation: item for item in projection.did
              if item.citation in request_spans and dict(item.fields).get("type") == "model"}
    if not is_window:
        return 1, max(0, len(models) - 1)
    turns = 0
    for item in models.values():
        try:
            attrs = json.loads(evidence_text(item, projection)).get("attributes") or {}
        except (EvidenceError, ValueError, AttributeError):
            continue
        if isinstance(attrs, dict) and str(
            attrs.get("wake.pass_id") or attrs.get("nora.tag_id") or ""
        ) in closed_passes:
            turns += 1
    return max(1, turns), 0


def projection_budget(projection: Projection) -> int:
    """Bound the extra evidence from captured turns and tool execution."""
    allowances, additional = _evidence_turns(projection)
    base = (MAX_PROJECTION_BYTES * allowances
            + min(additional * _ADDITIONAL_TURN_BYTES, MAX_PROJECTION_BYTES))
    if not any(dict(item.fields).get("type") == "tool" for item in projection.did):
        return base
    retained = tuple(item for item in projection.earlier
                     if dict(item.fields).get("source") == "tool_result")
    encoded = _payload([asdict(item) for item in (*projection.did, *retained)])
    original = _payload([asdict(original_evidence(item, projection) if _failed_tool(item) else item)
                         for item in projection.did])
    return min(base + max(len(encoded.encode()), len(original.encode())),
               _PROJECTION_CEILING * allowances)


def fit_projection(
    projection: Projection, sources: dict[str, Source], *, max_input_bytes: int | None = None,
) -> Projection:
    """Factor repeated components and enforce the canonical evidence limit."""
    projection = _factor(projection, sources)
    limit = projection_budget(projection) if max_input_bytes is None else max_input_bytes
    parts = _projection_parts(projection)
    size = len(_payload(parts).encode())
    if size > limit:
        if evidence := current():
            evidence.record("projection.budget_exceeded", bytes=size, limit_bytes=limit, sections={
                part: {"bytes": len(_payload(items).encode()), "items": len(items)}
                for part, items in parts.items()
            })
        raise EvidenceError("projection exceeds the evidence budget")
    return projection


def evidence_text(item: EvidenceItem, projection: Projection) -> str:
    """Reconstruct the original text from retained whole values or exact segments."""
    fields = dict(item.fields)
    if "text_ref" not in fields and fields.get("text_encoding") != "segments_with_refs":
        return item.text
    references = {reference.citation: reference.text for reference in projection.earlier}
    try:
        if "text_ref" in fields:
            return references[fields["text_ref"]]
        def restore(segment: str | list[str]) -> str:
            if isinstance(segment, str):
                return segment
            ref, *encoding = segment
            text = references[ref]
            return _result_encodings(text)[encoding[0]] if encoding else text

        return "".join(map(restore, json.loads(item.text)))
    except (IndexError, KeyError, TypeError, ValueError) as exc:
        raise EvidenceError("retained projection text cannot be resolved") from exc


def original_evidence(item: EvidenceItem, projection: Projection) -> EvidenceItem:
    """Resolve retained text and strip the encoding fields before refactoring."""
    return replace(item, text=evidence_text(item, projection), fields=tuple(
        field for field in item.fields if field[0] not in {"text_ref", "text_encoding"}))


async def project(
    evidence: RunEvidence,
    *,
    cursor: tuple[int, int],
    root: SpanContext,
    engine: AsyncEngine,
    boundary: EffectBoundary,
    effect_scope: EffectScope,
    scope: tuple[EvidenceItem, ...] = (),
    facts: tuple[EvidenceItem, ...] = (),
    bind: Mapping[str, str | tuple[str, ...]] | None = None,
    span_cursor: tuple[int, int] | None = None,
    read_by_judge: bool = True,
) -> TrialProjection:
    """Project a settled trial, or raise EvidenceError for an invalid measurement.

    The caller records `stimulus.started` before ingress and settles the same id from its owner's
    receipt; `bind` names span attributes tying in an unparented trace."""
    # The cursor precedes the trial root; the caller resolves scope and facts.
    window = evidence.since(cursor)
    spans, events = _subject_window(
        evidence.since(span_cursor) if span_cursor is not None else window, root, bind or {})
    sources: dict[str, Source] = {}
    inputs, outcomes, final = _stimuli(events, sources)
    shown, did = _span_items(spans, sources, _projection_clock(window))
    # The trial cursor also owns boundary events from outside the subject span tree.
    delivery_only = _delivery_only_fetches(window, spans)
    boundaries = tuple(_boundary_item(row, sources, delivery_only=row["event_id"] in delivery_only)
                       for row in window
                       if row["kind"] in {WORLD_FETCH, WORLD_UNAVAILABLE})
    async with frozen_reads(engine) as reads:
        effects = await read_effects(
            reads, since=boundary, unit=effect_scope.unit, events=events,
            rooms=effect_scope.rooms, people=effect_scope.people,
        )
    seeded = tuple(_seed_item(row, sources) for row in window if row["kind"] == SEED_WRITTEN)
    happened = seeded + tuple(_effect_item(row, sources) for row in effects["items"]) + boundaries
    for item in (*scope, *facts):
        if item.citation in sources:
            raise EvidenceError("duplicate projection citation")
        if {"text_ref", "text_encoding"} & dict(item.fields).keys():
            raise EvidenceError("scope and facts must supply original evidence text")
        sources[item.citation] = item
    projection = Projection(
        scope=scope, stimulus=inputs[-1], shown=shown, facts=facts, did=did,
        happened=happened + tuple(outcomes[:-1]), outcome=outcomes[-1], final=final,
        earlier=tuple(inputs[:-1]),
    )
    if read_by_judge:  # The size limit is a judge's.
        projection = fit_projection(projection, sources)
    return TrialProjection(
        **{part: getattr(projection, part) for part in PARTS},
        _sources=MappingProxyType(sources),
    )
