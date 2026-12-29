"""Choose past reflections by a rule, and count what each arm made of them.

`choose` writes one private corpus: each chosen reflection is a case whose window ends at the
poll that took it up. It expects nothing, so no judge reads it. `count` reads finished runs of
such a corpus and prints one row per reflection and arm, in numbers only.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import sys
from collections import Counter
from collections.abc import Collection, Iterable, Mapping, Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import yaml

from evals.digest import _load
from evals.plan import source_option
from nora.subject.effects import tool_outcome
from nora.subject.eval_evidence import EvidenceError
from nora.subject.past_reflections import PastReflection, closed_reflections
from nora.subject.sandbox import _sibling

PARTS = ("small", "middle", "large")
_WRITES = ("graph_propose", "graph_commit")


def chosen(
    past: Iterable[PastReflection], zone: ZoneInfo, left_out: Collection[str] = (),
) -> list[tuple[str, str, PastReflection]]:
    """Three of each day: its reflections by size, then id, in three equal parts, and from each
    part the one whose id has the lowest SHA-256."""
    days: dict[str, list[PastReflection]] = {}
    for one in past:
        if one.pass_id not in left_out:
            days.setdefault(one.claimed.astimezone(zone).date().isoformat(), []).append(one)
    picked = []
    for day, found in sorted(days.items()):
        found.sort(key=lambda one: (len(one.keys), one.pass_id))
        size, more = divmod(len(found), len(PARTS))
        start = 0
        for index, part in enumerate(PARTS):
            end = start + size + (index < more)
            if end > start:
                picked.append((day, part, min(
                    found[start:end],
                    key=lambda one: hashlib.sha256(one.pass_id.encode()).hexdigest())))
            start = end
    return picked


def corpus(
    picked: Sequence[tuple[str, str, PastReflection]], *, name: str, unit: str,
    room: tuple[str, str], tick: timedelta, k: int,
) -> dict[str, Any]:
    cases = []
    for day, part, one in picked:
        # The clock of a window counts milliseconds, and its polls start one tick before.
        poll = one.claimed.replace(microsecond=one.claimed.microsecond // 1000 * 1000)
        cases.append({
            "id": f"{day}_{part}", "version": 1,
            "anchor": {"platform": room[0], "conversation_id": room[1],
                       "before_ms": _ms(poll - tick)},
            "requires": [],
            "tags": [f"live={one.pass_id}", f"same={one.id_at(unit, poll)}",
                     f"stimuli={len(one.keys)}"],
            "stimuli": [{"id": "reflection",
                         "window": {"until_ms": _ms(poll), "recorded_deliveries": []}}],
            "expect": [],
        })
    return {"schema_version": 1, "corpus": name, "defaults": {"k": k, "bind": "pass@k"},
            "cases": cases}


def _ms(at: datetime) -> int:
    return round(at.timestamp() * 1000)


def _write(path: Path, text: str) -> None:
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w",
                   encoding="utf-8") as file:
        file.write(text)


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    return "".join(part.get("text", "") for part in content or () if isinstance(part, dict))


def _requests(events: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The model requests of a reflection: the ones that offer it its own writes."""
    bodies = []
    for event in events:
        body = (event.get("attributes") or {}).get("nora.model.request.body")
        if body is None:
            continue
        request = json.loads(body)
        if "graph_propose" in {t["function"]["name"] for t in request.get("tools") or ()}:
            bodies.append(request)
    return bodies


def _operations(
    events: Iterable[Mapping[str, Any]],
) -> list[tuple[str, Mapping[str, Any], str]]:
    """Each operation asked for, with its tool and what came of it."""
    found = []
    for event in events:
        tool = event.get("tool") or {}
        if event["kind"] != "tool_finished" or tool.get("name") not in _WRITES:
            continue
        asked = (tool.get("input") or {}).get("operations")
        answers = tool_outcome(event.get("result")).get("operations") or []
        for index, raw in enumerate(asked if isinstance(asked, list) else ()):
            status = answers[index].get("status") if index < len(answers) else "unanswered"
            found.append((tool["name"], raw if isinstance(raw, dict) else {}, str(status)))
    return found


def _plan(raw: Mapping[str, Any]) -> str:
    """When and where a plan would act: a time or the kind of its condition, and its rooms."""
    trigger = raw.get("trigger") or {}
    when = trigger.get("at") if trigger.get("kind") == "time" else trigger.get("form")
    return f"{when or 'no trigger'} in {' '.join(raw.get('rooms') or ()) or 'no room'}"


def counted(row: Mapping[str, Any], events: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """One trial in numbers. `silent`: no plan was opened."""
    requests, operations = _requests(events), _operations(events)
    taken = Counter((tool, raw.get("op")) for tool, raw, status in operations
                    if status == "admitted")
    first = requests[0]["messages"] if requests else []
    wakes = [event for event in events if event["kind"] == "window.wake"]
    usage = row.get("usage") or {}
    return {
        "case": row["id"], "error": row.get("error"),
        "pass_ids": [wake["pass_id"] for wake in wakes],
        "stimuli": sum(wake["item_count"] for wake in wakes),
        "system_chars": sum(len(_text(m["content"])) for m in first if m["role"] == "system"),
        "prompt_chars": sum(len(_text(m["content"])) for m in first if m["role"] == "user"),
        "steps": len(requests),
        "input_tokens": usage.get("input_tokens"), "output_tokens": usage.get("output_tokens"),
        "asked": len(operations), "taken": sum(taken.values()),
        "refused": sum(status == "refused" for _, _, status in operations),
        "notes_written": taken["graph_propose", "create_claim"],
        "notes_revised": taken["graph_propose", "revise"],
        "notes_retired": taken["graph_propose", "retire"],
        "plans_opened": taken["graph_commit", "open"],
        "plans": [_plan(raw) for tool, raw, status in operations
                  if (tool, raw.get("op"), status) == ("graph_commit", "open", "admitted")],
        "silent": not taken["graph_commit", "open"],
        "look_ups": dict(sorted(Counter(
            event["tool"]["name"] for event in events
            if event["kind"] == "tool_finished" and event["tool"]["name"] not in _WRITES
        ).items())),
    }


_SHOWN = ("same", "stimuli", "system_chars", "prompt_chars", "live_chars", "apart", "steps",
          "input_tokens", "output_tokens", "asked", "taken", "refused", "notes_written",
          "notes_revised", "notes_retired", "plans_opened", "silent", "error")


def compared(
    arms: Mapping[str, Path], cases: Mapping[str, Mapping[str, str]],
    live: Mapping[str, Mapping[str, int]],
) -> list[dict[str, Any]]:
    """Every arm's trials beside what the live reflection was given."""
    rows = []
    for arm, directory in arms.items():
        _, trials = _load(directory)
        for row, events in trials:
            result = counted(row, events)
            named = cases.get(row["id"].rsplit("/", 1)[0].rsplit("@", 1)[0], {})
            chars = live.get(named.get("live", ""), {}).get("chars")
            rows.append({
                **result, "arm": arm, "live": named.get("live"),
                "same": result["pass_ids"] == [named.get("same")], "live_chars": chars,
                "apart": (f"{100 * (result['prompt_chars'] - chars) / chars:+.1f} %"
                          if chars else None),
            })
    return sorted(rows, key=lambda row: (row["case"], list(arms).index(row["arm"])))


def table(rows: Sequence[Mapping[str, Any]]) -> str:
    head = ("case", "arm", *_SHOWN)
    lines = ["| " + " | ".join(name.replace("_", " ") for name in head) + " |",
             "|" + "---|" * len(head)]
    lines += ["| " + " | ".join(
        {True: "yes", False: "no", None: ""}.get(row[name], str(row[name]))
        if isinstance(row[name], bool | None) else str(row[name]) for name in head) + " |"
        for row in rows]
    return "\n".join(lines) + "\n"


def _tags(path: Path) -> dict[str, dict[str, str]]:
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    return {case["id"]: dict(tag.split("=", 1) for tag in case["tags"] if "=" in tag)
            for case in document["cases"]}


def _arm(value: str) -> tuple[str, Path]:
    name, _, directory = value.partition("=")
    if not name or not directory:
        raise argparse.ArgumentTypeError("an arm is NAME=RUN_DIRECTORY")
    return name, Path(directory)


def reflections_main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m evals reflections", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    choose = commands.add_parser("choose", help="write the corpus of chosen reflections")
    source_option(choose)
    choose.add_argument("--saved-database", required=True, metavar="NAME")
    choose.add_argument("--unit", required=True)
    choose.add_argument("--room", required=True, metavar="PLATFORM:ID",
                        help="a shared room of the unit, to compose the subject in")
    choose.add_argument("--since", required=True, type=datetime.fromisoformat)
    choose.add_argument("--until", required=True, type=datetime.fromisoformat)
    choose.add_argument("--zone", default="Asia/Hong_Kong", type=ZoneInfo)
    choose.add_argument("--leave-out", action="append", default=[], metavar="PASS_ID")
    choose.add_argument("--tick-seconds", type=float, default=30.0,
                        help="the configured seconds between two polls")
    choose.add_argument("--k", type=int, default=1, help="how often each arm plays each one")
    choose.add_argument("--out", type=Path, required=True,
                        help="a new file; its name is the corpus's")
    count = commands.add_parser("count", help="count what each arm did")
    count.add_argument("arms", nargs="+", type=_arm, metavar="ARM=RUN_DIRECTORY")
    count.add_argument("--corpus", type=Path, required=True)
    count.add_argument("--live", type=Path,
                       help="JSON of what the live ones were given: {pass id: {chars: n}}")
    count.add_argument("--out", type=Path, help="also write every row, plans and look-ups named")
    args = parser.parse_args(argv)
    try:
        if args.command == "choose":
            url = _sibling(args.source_url, args.saved_database)
            past = asyncio.run(closed_reflections(url, args.unit, args.since, args.until))
            picked = chosen(past, args.zone, args.leave_out)
            platform, _, room = args.room.partition(":")
            _write(args.out, yaml.safe_dump(corpus(
                picked, name=args.out.stem, unit=args.unit, room=(platform, room),
                tick=timedelta(seconds=args.tick_seconds), k=args.k), sort_keys=False))
            print(f"{len(picked)} of {len(past)} reflections; "
                  f"sha256 {hashlib.sha256(args.out.read_bytes()).hexdigest()}")
            for day, part, one in picked:
                print(f"{day} {part:6} {len(one.keys):4} stimuli  {one.pass_id}")
            return 0
        rows = compared(dict(args.arms), _tags(args.corpus),
                        json.loads(args.live.read_text()) if args.live else {})
        if args.out is not None:
            _write(args.out, json.dumps(rows, ensure_ascii=False, indent=1))
        print(table(rows), end="")
        return 0
    except (EvidenceError, OSError, ValueError, KeyError) as exc:
        print(f"reflections: {type(exc).__name__}: {str(exc)[:300]}", file=sys.stderr)
    return 2
