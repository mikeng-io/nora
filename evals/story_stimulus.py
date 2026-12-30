"""An invented story as a stimulus: its settings, its bridges' files, and the run of one part."""

from __future__ import annotations

import base64
import hashlib
import json
import os
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager, nullcontext
from dataclasses import asdict, replace
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

from aiohttp import web

from evals.case import Case, Stimulus, World
from evals.frontdoor import Settled
from evals.outside import Outside, outside_entries
from nora.subject.decoder_admission import PinnedDecoders, decoders_admitted
from nora.subject.eval_evidence import EvidenceError, current
from nora.subject.journey import JourneyDriver
from nora.subject.obtain import SemanticClock
from nora.subject.story import Story, StoryError, load_story
from nora.subject.story_play import Lived, StoryPlayer
from nora.subject.story_unit import bridge_files, heard, platforms

#: What a story's own pictures are sealed with; it guards nothing real.
MEDIA_KEY_ENV = "NORA_STORY_MEDIA_KEY"
MEDIA_KEY = base64.b64encode(hashlib.sha256(b"invented pictures").digest()).decode()
PLAYED = "story.lived"
#: On the application of a trial's model: the trial plays a story.
IN_A_STORY = web.AppKey("in_a_story", bool)
_OUTSIDE = "outside.yaml"


def outside_bytes(directory: Path) -> bytes:
    """What a story's outside world is made of, so that the story's digest covers it."""
    path = directory / _OUTSIDE
    return path.read_bytes() if path.is_file() else b""


@lru_cache(maxsize=4)
def _loaded(directory: Path, sha256: str) -> Story:
    try:
        story = load_story(directory, outside=outside_bytes)
    except StoryError as exc:
        raise EvidenceError(f"story {directory.name!r}: {exc}") from None
    if story.digest != sha256:
        raise EvidenceError(f"story {directory.name!r} changed after its corpus was written")
    return story


def story_of(case: Case) -> Story | None:
    part = case.stimuli[0].story if case.stimuli else None
    return None if part is None else _loaded(part.directory, part.sha256)


def outside_of(story: Story, before: datetime | None = None) -> Outside | None:
    return (Outside(outside_entries(story.outside, _OUTSIDE), before=before)
            if story.outside else None)


def world_of(case: Case) -> World:
    """The case's world; a story's own outside answers in it, on the clock of the trial and up to
    the end of the part that is played."""
    story, part = story_of(case), case.stimuli[0].story if case.stimuli else None
    if story is None or part is None:
        return case.world
    until = datetime.fromtimestamp(part.until_ms / 1000, UTC)
    return replace(case.world, outside=outside_of(story, until))


def story_overrides(story: Story | None) -> dict[str, Any]:
    """The settings a story needs whatever the deployment has: its rooms' bridges, and its ears."""
    if story is None:
        return {}
    return {
        **{f"platforms.{name}.{key}": value for name in sorted(platforms(story))
           for key, value in (("enabled", True), ("mode", "bridge"))},
        "speech.stt.enabled": True, "media.enabled": True,
        "media.encryption_key_env": MEDIA_KEY_ENV,
        **({"analytics.enabled": True} if story.spans else {}),
    }


@contextmanager
def story_media(story: Story | None, decoders: PinnedDecoders | None) -> Iterator[None]:
    """What a story's pictures need in this process while its subject lives: the key they are
    sealed with, and the decoder that readies a file for the model that reads it."""
    if story is not None:
        os.environ[MEDIA_KEY_ENV] = MEDIA_KEY
    admitted = (decoders_admitted(decoders) if story is not None and decoders is not None
                else nullcontext())
    try:
        with admitted:
            yield
    finally:
        os.environ.pop(MEDIA_KEY_ENV, None)


def story_files(story: Story | None) -> dict[str, bytes]:
    return {} if story is None else bridge_files(story)


def story_applications(story: Story | None) -> dict[str, web.Application]:
    """The service that hears voice messages, which knows the words of each."""
    if story is None:
        return {}

    async def hear(request: web.Request) -> web.Response:
        words = heard(story, await request.read())
        return web.Response(status=404) if words is None else web.json_response({"text": words})

    app = web.Application()
    app.router.add_post("/v1/audio/transcriptions", hear)
    return {"speech.stt.endpoint": app}


def _receipt(lived: Lived) -> dict[str, Any]:
    return {
        "since_ms": int(lived.since.timestamp() * 1000),
        "until_ms": int(lived.until.timestamp() * 1000),
        "turns": len(lived.admitted),
        "events": list(lived.admitted), "private_turns": list(lived.private_turns),
        "wakes": [{"pass_id": wake.pass_id, "at_ms": int(wake.claimed_at.timestamp() * 1000),
                   "item_count": wake.item_count, "state": wake.state} for wake in lived.wakes],
        "window_passes": [wake.pass_id for wake in lived.wakes if wake.state == "closed"],
    }


def story_phases(events: Iterable[Mapping[str, Any]]) -> dict[str, float] | None:
    """How long a trial on a story took to copy its state, to start, and in each phase of play."""
    phases: dict[str, float] = {}
    for row in events:
        if row["kind"] == "trial.startup":
            phases |= {"copy": row["clone_seconds"], "start": row["seconds"] - row["clone_seconds"]}
        elif row["kind"] == PLAYED:
            return {name: round(s, 3) for name, s in (phases | row["seconds"]).items()}
    return None


def verify_stories(cases: Iterable[Case]) -> None:
    """Refuse a plan whose stories cannot be played, or are not those it was written from."""
    for case in cases:
        world_of(case)


def story_order(case: Case) -> tuple[bool, int]:
    """A part that keeps a state comes before those that go on from it."""
    if story_of(case) is None:
        return False, 0
    return case.stimuli[-1].checkpoint is None, case.anchor.before_ms


async def run_story_stimulus(
    case: Case, driver: JourneyDriver, stimulus: Stimulus, clock: SemanticClock, *,
    advance: Callable[[datetime, str], None], timeout_seconds: float, pictures_read: bool,
) -> Settled:
    """Play the story up to the stimulus's end and record what came of it."""
    evidence, story = current(), story_of(case)
    assert evidence is not None and story is not None and stimulus.story is not None
    until = datetime.fromtimestamp(stimulus.story.until_ms / 1000, UTC)
    evidence.record("stimulus.started", stimulus_id=stimulus.id, at_ms=driver.semantic_now_ms(),
                    input={"story": story.name, "sha256": story.digest,
                           "until_ms": stimulus.story.until_ms})
    player = StoryPlayer(
        story, driver, clock, since=datetime.fromtimestamp(case.anchor.before_ms / 1000, UTC),
        advance=advance, pictures_read=pictures_read, window_seconds=timeout_seconds)
    lived = await player.play(until)
    written = json.loads(json.dumps(asdict(lived), default=str))
    evidence.record(PLAYED, stimulus_id=stimulus.id, **written)
    return Settled("settled", _receipt(lived))
