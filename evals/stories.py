"""Write what plan and run need of an invented story: its corpora, its people and its policy.

`<story>-live` plays the story once, up to each time of decision, and keeps the state there; a later
one goes on from the earlier. `<story>` goes on from a kept state to where watching ends, as often
and with as many arms as is asked. Decisions that share both times are one case.
"""

from __future__ import annotations

import argparse
import hashlib
import sys
from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import yaml

from evals.case import CorpusDefaults
from evals.plan import REPO, clean_head
from evals.reflections import _write
from evals.story_stimulus import outside_bytes, outside_of
from nora.subject.bridge_stubs import PLATFORMS as BRIDGES
from nora.subject.story import Decision, Story, StoryError, load_story
from nora.subject.story_unit import (
    address,
    anchor_room,
    identity_toml,
    own_account,
    platforms,
    policy_toml,
)

#: The selector of a plan for both corpora: the state is made, then every case goes on from it.
EVERY = "story"


def _ms(at: Any) -> int:
    return int(at.timestamp() * 1000)


def kept_name(story: Story, live_until: datetime, build: str) -> str:
    """The kept state of this story, at this time, as this build of Nora lived it."""
    named = "\x1f".join((story.digest, live_until.isoformat(), build))
    return f"story_{hashlib.sha256(named.encode()).hexdigest()[:24]}"


def _together(decisions: Iterable[Decision]) -> dict[datetime, dict[datetime, list[str]]]:
    """The decisions by the state they start from, then by how long they are watched."""
    states: dict[datetime, dict[datetime, list[str]]] = {}
    for one in sorted(decisions, key=lambda one: (one.live_until, one.watch_until)):
        states.setdefault(one.live_until, {}).setdefault(one.watch_until, []).append(one.key)
    return states


def _world(story: Story) -> dict[str, Any]:
    there = platforms(story)
    return {
        "transports": {name: "up" if name in there else "not_running" for name in sorted(BRIDGES)},
        "handles": {name: own_account(story, name) for name in sorted(there)},
    }


def _case(
    story: Story, identifier: str, *, since_ms: int, until_ms: int, saves: str | None = None,
    goes_on_from: str | None = None,
) -> dict[str, Any]:
    platform, room = address(story, anchor_room(story))
    part = {"directory": str(story.directory), "sha256": story.digest, "until_ms": until_ms}
    return {
        "id": identifier, "version": 1, "tags": [EVERY],
        "anchor": {"platform": platform, "conversation_id": room,
                   "before_ms": since_ms},
        **({"from_checkpoint": goes_on_from} if goes_on_from else {}),
        "world": _world(story),
        "stimuli": [{"id": "story", "story": part, **({"checkpoint": saves} if saves else {})}],
        "expect": [],
    }


def _corpus(name: str, defaults: CorpusDefaults, cases: list[dict[str, Any]]) -> dict[str, Any]:
    return {"schema_version": 1, "corpus": name,
            "defaults": {"k": defaults.k, "bind": defaults.bind}, "cases": cases}


def corpora(story: Story, *, build: str, k: int) -> dict[str, dict[str, Any]]:
    live, tried = [], []
    since_ms, kept = _ms(story.events[0].at - timedelta(minutes=1)), None
    for live_until, watched in _together(story.decisions.values()).items():
        name, until_ms = kept_name(story, live_until, build), _ms(live_until)
        keys = [key for together in watched.values() for key in together]
        live.append(_case(story, "-".join((story.name, *keys, "live")), since_ms=since_ms,
                          until_ms=until_ms, saves=name, goes_on_from=kept))
        tried += [_case(story, "-".join((story.name, *together)), since_ms=until_ms,
                        until_ms=_ms(watch_until), goes_on_from=name)
                  for watch_until, together in watched.items()]
        since_ms, kept = until_ms, name
    return {name: _corpus(name, CorpusDefaults(times, "pass@k"), cases) for name, times, cases in (
        (f"{story.name}-live", 1, live), (story.name, k, tried))}


def story_main(argv: Sequence[str], *, root: Path = REPO) -> int:
    parser = argparse.ArgumentParser(prog="python -m evals story", description=__doc__)
    parser.add_argument("directory", type=Path, help="the story")
    parser.add_argument("--k", type=int, default=1, help="how often each arm goes on from a state")
    parser.add_argument("--out", type=Path, required=True, metavar="DIRECTORY",
                        help="a new private directory outside every checkout")
    args = parser.parse_args(argv)
    try:
        if args.k < 1:
            raise ValueError("--k must be positive")
        story = load_story(args.directory, outside=outside_bytes)
        outside_of(story)  # refuses one that is not in its form
        written = corpora(story, build=clean_head(root), k=args.k)
        (args.out / "corpora").mkdir(mode=0o700, parents=True)
        for name, corpus in written.items():
            _write(args.out / "corpora" / f"{name}.yaml",
                   yaml.safe_dump(corpus, sort_keys=False, allow_unicode=True))
        _write(args.out / "identity.toml", identity_toml(story))
        _write(args.out / "policy.toml", policy_toml(story))
    except (StoryError, OSError, ValueError) as exc:
        print(f"refusing the story: {exc}", file=sys.stderr)
        return 2
    print(f"{story.name}: {len(story.said)} said, {len(story.replies)} replies to Nora, "
          f"{len(story.spans)} whereabouts, "
          f"{len(story.decisions)} decisions; sha256 {story.digest}")
    print(f"plan {EVERY!r}, or {' and '.join(map(repr, written))} apart, "
          f"with --corpora {args.out / 'corpora'}")
    return 0
