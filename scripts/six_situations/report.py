"""The tables of a run, and the sheet a person judges it by."""

from __future__ import annotations

import json
from pathlib import Path
from random import Random
from typing import Any

from .story import Story

_ORDER = ("ben", "ben-next", "offer", "quiet", "quiet-next", "binlo", "approval", "demo")


def _reports(out: Path) -> list[dict[str, Any]]:
    found = [json.loads(path.read_text(encoding="utf-8")) for path in out.glob("*.report.json")]
    return sorted(found, key=lambda one: (
        _ORDER.index(one["story"]) if one["story"] in _ORDER else len(_ORDER), one["story"],
        one["condition"] == "given"))


def _where(found: list[dict[str, str]]) -> str:
    blocks: dict[str, list[str]] = {}
    for one in found:
        block, _, row = one["where"].partition(" ")
        blocks.setdefault(block, []).append(row)
    return "; ".join(f"{block} {', '.join(rows[:3])}" + (" …" if len(rows) > 3 else "")
                     for block, rows in blocks.items()) or "**not there**"


def tables(out: Path) -> str:
    """What decides each run, and where it stood before the model."""
    lines: list[str] = []
    for one in _reports(out):
        if one["condition"] != "wake":
            continue
        lines += ["", f"**{one['story']}**: woken at {one['at'][:16]} by "
                  + ", ".join(f"{count} {name}" for name, count in one["woken_by"].items())
                  + f"; {one['prompt_characters']} characters; {one['requests']} requests; "
                  + one["outcome"], "", "| what decides it | where it stands |", "|---|---|"]
        lines += [f"| {sign} | {_where(found)} |" for sign, found in one["signs"].items()]
    answers = [one for one in _reports(out) if one["condition"] != "wake"]
    if answers:
        lines += ["", "| question | condition | the talk that decides it | who said it is shown "
                  "| rows read, by distance | outcome | requests |",
                  "|---|---|---|---|---|---|---|"]
    for one in answers:
        at = dict.fromkeys(_where(found) for found in one["signs"].values())
        lines.append("| " + " | ".join((
            one["story"], one["condition"], " / ".join(at),
            f"{one['speakers_shown']} of {len(one['signs'])} lines",
            f"{one['rows_read']}, {json.dumps(one['by_distance'])}", one["outcome"],
            str(one["requests"]))) + " |")
    return "\n".join(lines).strip()


def _asked(points: tuple[str, ...]) -> list[str]:
    return [f"- [ ] yes [ ] no: {point}" for point in points]


def _quoted(text: str) -> list[str]:
    return [f"> {line}" for line in text.splitlines()]


def _what_nora_did(one: dict[str, Any]) -> list[str]:
    lines = [f"It ended as: {one['outcome']}.", "", "Left behind:", ""]
    lines += [f"- {json.dumps(row, ensure_ascii=False)}" for row in one["left_behind"]] or [
        "- nothing"]
    for call in one["tools"]:
        lines += ["", f"Step {call['step']}, tool `{call['tool']}`:",
                  *(line for part in ("given", "answered")
                    for line in _quoted(json.dumps(call[part], ensure_ascii=False)[:2000]))]
    if one["model_said"]:
        lines += ["", "Its own last words:", *_quoted(one["model_said"][-1])]
    return lines


def sheet(out: Path, stories: list[Story]) -> str:
    """The answers to a question stand in an order that says nothing of their condition; the key
    to it is written to `key.json`, for after the judging."""
    reports, key = _reports(out), {}
    lines = ["# Six situations: the judge's sheet", "",
             "Answer each point with yes or no. The points were written before any run. Do not "
             "open `key.json` before all of them are answered."]
    for story in stories:
        mine = [one for one in reports if one["story"] == story.id]
        if not mine:
            continue
        lines += ["", f"## {story.id}: {story.kind}"]
        if not story.question:
            lines += ["", *_what_nora_did(mine[0]), "", *_asked(story.points)]
            continue
        Random(f"{out.name}: {story.id}").shuffle(mine)  # noqa: S311 - only the order
        lines += ["", "What was said three weeks before:", "",
                  *(f"- {who}: {words}" for who, words in story.decisive.lines), "",
                  f"{story.asks} asks: {story.question}"]
        for number, one in enumerate(mine, 1):
            key[f"{story.id} {number}"] = one["condition"]
            said = "\n\n".join(part["words"] for part in one["said"]) or f"({one['outcome']})"
            lines += ["", f"### Answer {number}", "", *_quoted(said), "", *_asked(story.points)]
    (out / "key.json").write_text(json.dumps(key, indent=1), encoding="utf-8")
    return "\n".join(lines)
