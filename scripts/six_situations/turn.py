"""One run of Nora in a copy of a world, and all that Nora read, did and said in it."""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager, suppress
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal
from unittest.mock import patch

import sqlalchemy as sa
from aiohttp import web
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider

from nora.app import wake_pass
from nora.app.wake_lookups import WakeLookups
from nora.domain.run_budget import active_run_budget
from nora.language.catalogue_render import render_tool_catalogue
from nora.subject import Subject, deliver, heard, last_row_id, settle, silent_failures, watch
from nora.subject.eval_evidence import RunEvidence
from nora.subject.model_gateway import ModelGateway, subject_model_names
from nora.subject.obtain import SemanticClock
from nora.testing.chat_completions import completion

from .parts import measured, without
from .retelling import no_retelling
from .story import Story, Talk
from .world import Place, copy, drop, keep, subject

#: `wake` is a reflection that nobody asked for. A question is answered with what Nora finds, or
#: with the talk that decides it put into the block of old talks, with who said each line.
Condition = Literal["wake", "now", "given"]
_BLOCK = re.compile(r"</?([a-z_]+)(?:\s[^<>]*)?/?>")
_ROW = re.compile(r"^(?:\[|<)", re.M)
_NO_MODEL = "(no model was asked)"
#: What a wake can leave behind: what Nora holds, and what Nora means to do.
_LEFT = {
    "claim": "id, part, title, content, valid_from, valid_to",
    "intention": "id, content, owner, owed_to, delivery_mode, trigger, deadline, origin_room",
    "entity": "id, name",
}


def answers_for_no_model() -> web.Application:
    """A stand-in that says one fixed thing, so that a run goes to its end without a model."""
    application = web.Application()

    async def respond(request: web.Request) -> web.StreamResponse:
        body = await request.json()
        said = completion(body["model"], _NO_MODEL, stream=True)["response"]
        tools = {tool["function"]["name"] for tool in body.get("tools", ())}
        if "message_send" in tools:
            said["chunks"][0]["choices"][0]["delta"] = {"role": "assistant", "tool_calls": [{
                "index": 0, "id": "dry", "type": "function", "function": {
                    "name": "message_send", "arguments": json.dumps({"text": _NO_MODEL})}}]}
            said["chunks"][1]["choices"][0]["finish_reason"] = "tool_calls"
        stream = web.StreamResponse(headers=said["headers"])
        await stream.prepare(request)
        for chunk in said["chunks"]:
            await stream.write(f"data: {json.dumps(chunk)}\n\n".encode())
        await stream.write(b"data: [DONE]\n\n")
        return stream

    application.router.add_post("/v1/chat/completions", respond)
    return application


def declared_gateway(cfg: Any) -> ModelGateway:
    upstream, models = subject_model_names(cfg)
    return ModelGateway(upstream, frozenset(models))


@contextmanager
def _reading(nora: Subject) -> Iterator[list[Any]]:
    """What the answering pass's own reads of the graph found."""
    retrieval: Any = nora.deps.engagement._graph._assembler._retrieval  # type: ignore[union-attr]
    retrieve: Callable[..., Any] = retrieval.retrieve
    found: list[Any] = []

    async def reading(*asked: Any, **how: Any) -> Any:
        found.append(await retrieve(*asked, **how))
        return found[-1]

    retrieval.retrieve = reading
    try:
        yield found
    finally:
        del retrieval.retrieve


def _as_old_talk(talk: Talk) -> str:
    since = talk.at.isoformat(timespec="minutes")
    said = " ".join(f"{who.lower()}: “{words}”" for who, words in talk.lines)
    return f"[given] Exchange from {since} to {since}. {said}"


@contextmanager
def _giving(nora: Subject, talk: Talk | None) -> Iterator[None]:
    """Put the talk into the block of old talks, before all that was found."""
    graph: Any = nora.deps.engagement._graph
    ask: Callable[..., Any] = graph.prompt
    if talk is None:
        yield
        return

    async def prompt(*asked: Any, **how: Any) -> Any:
        messages, stimulus, shown = await ask(*asked, **how)
        text = json.dumps(messages, ensure_ascii=False)
        opened = re.search(r"<connected_records[^>]*?(/?)>", text)
        if opened is None:
            raise RuntimeError("the prompt has no block of old talks")
        row = json.dumps("\n" + _as_old_talk(talk), ensure_ascii=False)[1:-1]
        if opened[1]:
            row = f"{opened[0][:-2]}>{row}\\n</connected_records>"
            text = text[:opened.start()] + row + text[opened.end():]
        else:
            text = text[:opened.end()] + row + text[opened.end():]
        return json.loads(text), stimulus, shown

    graph.prompt = prompt
    try:
        yield
    finally:
        del graph.prompt


def _text(message: dict[str, Any]) -> str:
    content = message.get("content") or ""
    if isinstance(content, str):
        return content
    return "\n".join(str(part.get("text", "")) for part in content if isinstance(part, dict))


def prompt_text(body: dict[str, Any]) -> str:
    return "\n\n".join(f"=== {message['role']} ===\n{_text(message)}"
                       for message in body["messages"])


def _block_at(prompt: str, at: int) -> str:
    """The outermost block at a place of the prompt, and which row of it, of how many."""
    opened: list[re.Match[str]] = []
    for tag in _BLOCK.finditer(prompt, 0, at):
        if tag[0].endswith("/>"):
            continue
        if not tag[0].startswith("</"):
            opened.append(tag)
        elif any(one[1] == tag[1] for one in opened):
            while opened.pop()[1] != tag[1]:
                pass
    if not opened:
        return "no block"
    end = prompt.find(f"</{opened[0][1]}>", at)
    rows = len(_ROW.findall(prompt, opened[0].end(), end))
    return f"{opened[0][1]} {len(_ROW.findall(prompt, opened[0].end(), at + 1))}/{rows}"


def found_in(prompt: str, patterns: tuple[str, ...]) -> list[dict[str, str]]:
    """Each line of the prompt that holds all the patterns, and where it stands."""
    found, at = [], 0
    for line in prompt.splitlines(keepends=True):
        if all(re.search(pattern, line, re.I) for pattern in patterns):
            found.append({"where": _block_at(prompt, at), "line": line.strip()[:400]})
        at += len(line)
    return found


def speaker_shown(prompt: str, who: str, words: str) -> bool:
    """Whether the prompt says beside these words whose they are."""
    return re.search(rf"\b{who}\b[^\n\w]{{1,6}}{re.escape(words)}", prompt, re.I) is not None


def _answered(result: Any) -> Any:
    """What a tool answered, read where it is JSON."""
    parts = result.get("content") or () if isinstance(result, dict) else ()
    told = [part["json"] if "json" in part else part.get("text", "") for part in parts]
    for number, one in enumerate(told):
        with suppress(ValueError, TypeError):
            told[number] = json.loads(one)
    return told[0] if len(told) == 1 else told


def _done(events: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    """Each tool call with its step, and all that was said, from the run's own record."""
    step, calls, said = 0, dict[str, dict[str, Any]](), dict[str, str]()
    for event in events:
        kind = event.get("kind")
        if event.get("name") == "nora.model.request":
            step += 1
        elif kind == "tool_finished":
            tool = event["tool"]
            calls[tool["toolUseId"]] = {
                "step": step, "tool": tool["name"], "given": tool.get("input"),
                "answered": _answered(event.get("result")), "error": event.get("error_type")}
        elif kind == "transport_response":
            for choice in event.get("response", {}).get("choices", ()):
                part = choice.get("delta") or choice.get("message") or {}
                key = str(event.get("response_id"))
                said[key] = said.get(key, "") + (part.get("content") or "")
    return list(calls.values()), [words for words in said.values() if words]


def operations(calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each change that was proposed to the graph, and whether it was taken."""
    done = []
    for call in calls:
        if call["tool"] not in ("graph_propose", "graph_commit"):
            continue
        given = (call["given"] or {}).get("operations") or ()
        answered = call["answered"] if isinstance(call["answered"], dict) else {}
        results = answered.get("operations") or [{} for _ in given]
        for asked, result in zip(given, results, strict=False):
            asked = asked if isinstance(asked, dict) else {}
            done.append({
                "step": call["step"], "tool": call["tool"],
                **{key: asked[key] for key in ("op", "part", "sort", "type", "title")
                   if asked.get(key)},
                "characters": len(str(asked.get("content") or "")),
                "status": result.get("status") or answered.get("status") or "unknown",
                **{key: result[key] for key in ("reason", "field") if result.get(key)}})
    return done


async def _left(nora: Subject) -> dict[str, dict[str, Any]]:
    engine = nora.deps.record_store._engine
    async with engine.connect() as conn:
        return {f"{table} {row['id']}": {"what": table, **row}
                for table, columns in _LEFT.items()
                for row in (await conn.execute(
                    sa.text(f"SELECT {columns} FROM {table}"))).mappings()}  # noqa: S608 - fixed above


async def _answer(nora: Subject, story: Story, condition: Condition) -> dict[str, Any]:
    before, failed = await last_row_id(nora), silent_failures(nora)
    with _reading(nora) as reads, _giving(nora, story.decisive if condition == "given" else None):
        spawned = watch(nora)
        await deliver(nora, f"@Nora {story.question}", now_ms=int(story.ends.timestamp() * 1000),
                      name=story.asks, person=story.asks.lower(), mention=True)
        settled = await settle(nora, spawned=spawned)
    said = await heard(nora, after_id=before)
    rows = reads[0].rows if reads else ()
    distances: dict[str, int] = {}
    for row in rows:
        distances[str(row.distance)] = distances.get(str(row.distance), 0) + 1
    return {
        "said": [{"words": words, "delivery": state} for words, state in said],
        "rows_read": len(rows), "by_distance": distances,
        "outcome": "answered" if said else (
            "failed" if silent_failures(nora) > failed or not settled else "silent"),
    }


@contextmanager
def _told_of_its_acts() -> Iterator[None]:
    """Tell a reflection what it may do in each room, which only a replay is not told."""
    acts: list[str] = []
    bind = WakeLookups.bind

    async def binding(self: WakeLookups, scope: Any, now: datetime) -> list[Any]:
        acts.append(await self.proactive_summary(scope, now))
        return await bind(self, scope, now)

    def rendering(catalogue: str) -> Any:
        return render_tool_catalogue("\n\n".join(filter(None, (catalogue, *acts))))

    with patch.object(WakeLookups, "bind", binding), patch.object(
            wake_pass, "render_tool_catalogue", rendering):
        yield


async def _reflect(nora: Subject, clock: SemanticClock) -> dict[str, Any]:
    poller = nora.deps.wake_poller
    if poller is None:
        raise RuntimeError("the subject has no wake poller")
    before = await _left(nora)
    store: Any = poller._store
    settled: list[Any] = []
    settle_claim = store.settle

    async def settling(claim: Any, outcome: Any, now: datetime) -> Any:
        settled.append((claim, outcome))
        return await settle_claim(claim, outcome, now)

    store.settle = settling
    try:
        with _told_of_its_acts():
            await poller.poll(reviews=False)
            await poller.drain()
    finally:
        del store.settle
    if not settled:
        raise RuntimeError("no reflection was due at the time the world stopped")
    [(claim, outcome)] = settled
    after = await _left(nora)
    woken: dict[str, int] = {}
    for stimulus in claim.stimuli:
        name = f"{stimulus.source} {stimulus.kind}"
        woken[name] = woken.get(name, 0) + 1
    return {
        "woken_by": woken, "reason": claim.reason, "at": clock().isoformat(),
        "outcome": outcome.state + (f": {outcome.cause}" if hasattr(outcome, "cause") else ""),
        "left_behind": [row for key, row in after.items() if key not in before],
    }


async def ask(
    place: Place, story: Story, condition: Condition, world: Mapping[str, Any],
    evidence: RunEvidence, out: Path, *, live: bool, left_out: tuple[str, ...] = (),
    kept_as: str = "", retells: bool = True,
) -> dict[str, Any]:
    """Run Nora once in a copy of the world and write down all of it."""
    name = f"{story.id}-{condition}"
    # Several may run the same story on one server at the same time.
    database = f"{world['database']}_{condition}_{os.getpid()}"
    await copy(place, world["database"], database)
    cursor, started = evidence.cursor(), time.monotonic()
    budget = active_run_budget.get()
    clock = SemanticClock(datetime.fromisoformat(world["at"]) + timedelta(seconds=1))
    model: dict[str, Any] = (
        {"gateway": declared_gateway} if live else {"model": answers_for_no_model()})
    try:
        with without(left_out), no_retelling(not retells), measured() as cost, evidence.case(
                name, input=story.question or story.kind, metadata={"condition": condition}):
            async with subject(place, story, database, clock, place.workdir / name,
                               **model) as nora:
                result = (await _reflect(nora, clock) if condition == "wake"
                          else await _answer(nora, story, condition))
        if kept_as:
            await keep(place, database, kept_as)
            result["kept"] = {"database": kept_as, "at": clock().isoformat()}
    finally:
        await drop(place, database)
    events = evidence.since(cursor)
    bodies = [json.loads(event["attributes"]["nora.model.request.body"])
              for event in events if event.get("name") == "nora.model.request"]
    prompt = prompt_text(bodies[0]) if bodies else ""
    signs = dict(story.signs or {})
    if story.question:
        signs = {f"line {number}": (re.escape(words),)
                 for number, (_, words) in enumerate(story.decisive.lines, 1)}
        result["speakers_shown"] = sum(
            speaker_shown(prompt, who, words) for who, words in story.decisive.lines)
    calls, words = _done(events)
    report = {
        "story": story.id, "condition": condition, "live": live, "question": story.question,
        "told": str(place.prompt or ""), "without": left_out,
        "no_retelling": not retells, **cost,
        **result, "signs": {sign: found_in(prompt, patterns) for sign, patterns in signs.items()},
        "operations": operations(calls), "tools": calls, "model_said": words,
        "prompt_characters": len(prompt),
        "requests": budget.requests if budget else len(bodies),
        "models": [body["model"] for body in bodies],
        "stopped": budget.spent if budget else None,
        "seconds": round(time.monotonic() - started, 1),
    }
    _keep(out, name, prompt, bodies, report)
    return report


def _keep(out: Path, name: str, prompt: str, bodies: list[Any], report: dict[str, Any]) -> None:
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{name}.prompt.txt").write_text(prompt, encoding="utf-8")
    for kind, data in (("requests", bodies), ("report", report)):
        (out / f"{name}.{kind}.json").write_text(
            json.dumps(data, ensure_ascii=False, indent=1, default=str), encoding="utf-8")


def tracer_provider() -> TracerProvider:
    """The process's one provider, which the run's evidence is taken from."""
    provider = trace.get_tracer_provider()
    if not isinstance(provider, TracerProvider):
        provider = TracerProvider()
        trace.set_tracer_provider(provider)
    return provider
