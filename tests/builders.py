"""Test-side builders for generated fixtures.

`nora.config`'s tree is pydantic (frozen `BaseModel`s), so every direct `model_copy` or constructor
use in the suite would break on a config change; they live here so that edits this file, not ten
others. Nothing outside this module may construct or copy a config object.
"""

from __future__ import annotations

import io
import re
import shutil
from collections.abc import Iterable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from PIL import Image

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.config import (
    Config,
    LimitsConfig,
    LoggingConfig,
    TracingConfig,
)
from nora.config import load as _load_config
from nora.domain.clearance import Clearance, for_room
from nora.domain.lineage import LiveRoom, RenderRoom, RoomFacts
from nora.policy import Conversation, Policy

REPO_ROOT = Path(__file__).resolve().parents[1]

#: The zone that Nora lives in, in a test that names none of its own.
HONG_KONG = ZoneInfo("Asia/Hong_Kong")


def room_lineage(
    persons: Any, conversation_id: str, *, circles: Iterable[Any] = (), location: bool = True,
    people: Iterable[str] | None = None, platform: str = "signal", unit: str = "unit",
    elsewhere: Iterable[str] = (),
) -> LineagePolicy:
    """What the tools of one group ask Clearance with: its people are those of `circles` unless
    named, and `location` is its switch. `elsewhere` are in a second group, where it is on."""
    circles = tuple(circles)
    listed = (people if people is not None
              else {person for circle in circles for person in circle.person_ids})
    room = Conversation(platform, frozenset({conversation_id}), frozenset(listed),
                        primary_id=conversation_id, unit=unit, location=location)
    second = Conversation(platform, frozenset({"second"}), frozenset(elsewhere),
                          primary_id="second", unit=unit, location=True)
    rooms = (room, second) if second.persons else (room,)
    policy = Policy(rooms, _by_id={(platform, r.primary_id): r for r in rooms}, _primary=unit)
    return LineagePolicy.from_policy(
        policy, circles=circles, access=IdentityAccess.for_files(persons, policy))


def room_clearance(
    here: str, people: Mapping[str, Iterable[str]] | None = None, *,
    present: Iterable[str] | None = None, unknown: int = 0, asked: bool = True,
) -> Clearance:
    """What the rooms of one unit let whoever is in `here` know. `people` are those of each Signal
    group, `present` who is there now, `unknown` how many there are nobody Nora knows; not `asked`,
    nobody could tell."""
    named = {room: frozenset(who) for room, who in (people or {here: {"anna"}}).items()}
    rooms = {room: RoomFacts("signal", frozenset({room}), "unit", who, primary_id=room)
             for room, who in named.items()}
    live = LiveRoom(frozenset(named[here] if present is None else present), unknown,
                    available=asked)
    return for_room(RenderRoom(rooms[here], tuple(rooms.values()), live=live, links=()))


def only_room(key: str, unit: str) -> dict[str, Any]:
    """What the computer block of a Signal group is read with, where it is the unit's only one."""
    return {"platform": "signal", "conversation_id": key, "unit": unit,
            "clearance": room_clearance(key)}


def used_by(tabs: Any, *rooms: str) -> None:
    """Every tab of an in-memory store as the queue records it when `rooms` used it."""
    for tab in list(tabs.rows.values()):
        tabs.rows[tab.id] = replace(tab, detail={**tab.detail, "rooms": list(rooms)})


def _with(obj: Any, path: str, value: Any) -> Any:
    head, _, rest = path.partition(".")
    if rest:
        value = _with(getattr(obj, head), rest, value)
    return obj.model_copy(update={head: value})


def override_config(base: Any, changes: dict[str, Any]) -> Any:
    """Return a copy of `base` with dotted-path fields replaced.

        override_config(cfg, {"store.data_dir": p, "engagement.trigger.min_interval_seconds": 0})

    Format-agnostic by contract: a future config change only touches `_with`,
    never a caller.
    """
    for path, value in changes.items():
        base = _with(base, path, value)
    return base


def make_limits(**kw: Any) -> LimitsConfig:
    return LimitsConfig(**{"turns": 4, "total_tokens": 64000, "output_tokens": 12000, **kw})


def make_logging_config(**kw: Any) -> LoggingConfig:
    # No `path`: the log goes to stdout, so there is nothing to resolve against
    # a base directory. The context argument stays because `model_validate` is how the
    # rest of these builders construct config models.
    data = {"level": "INFO", "format": "json", **kw}
    return LoggingConfig.model_validate(data, context={"base": REPO_ROOT})


def make_tracing_config(**kw: Any) -> TracingConfig:
    return TracingConfig(**{
        "enabled": False, "exporter": "file", "endpoint": "", "headers_env": "", **kw,
    })


#: The template ships every platform off; the suite's deployment has Signal connected.
_SIGNAL_OFF = ("enabled = false                  "
               "# off by default; needs a registered or linked Signal account")
_SIGNAL_ON = ("enabled = true                   "
              "# without SIGNAL_ACCOUNT its bridge waits, not set up")


def copy_example_config(tmp_path: Path) -> Path:
    """Copy the committed template into `tmp_path` and return the copy's path.

    R-B (`docs/engineering/conventions-rationale.md` «Test structure»): this is the ONE
    place in the suite that knows the template's name. A test reaches it
    through the `example_config_path` / `example_config` fixtures in
    `tests/conftest.py` — never by spelling `config.example.toml` itself — and
    `tests/architecture/test_config_comes_from_the_template.py` is the gate.
    The only tests that read the REAL `config.toml` are the ones whose subject
    is the deployment (the F11 drift gate, the R-24 budgets), pinned there.
    """
    cfg_path = tmp_path / "config.toml"
    template = (REPO_ROOT / "config.example.toml").read_text(encoding="utf-8")
    assert template.count(_SIGNAL_OFF) == 1, "the template's Signal switch moved"
    cfg_path.write_text(template.replace(_SIGNAL_OFF, _SIGNAL_ON), encoding="utf-8")
    shutil.copytree(REPO_ROOT / "nora" / "doctrine", tmp_path / "nora" / "doctrine",
                    dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__", "*.py"))
    return cfg_path


def load_example_config(tmp_path: Path) -> Config:
    """`copy_example_config`, loaded. For helpers that cannot take a fixture
    (the integration harness, a module-level driver); a test function takes
    the `example_config` fixture instead."""
    return _load_config(copy_example_config(tmp_path))


def gif_bytes(*colours: str, size: tuple[int, int] = (24, 16), ms: int = 200) -> bytes:
    """A GIF of one frame for each colour, each shown for `ms`, that starts again at its end."""
    frames = [Image.new("RGB", size, colour) for colour in colours]
    out = io.BytesIO()
    frames[0].save(out, "GIF", save_all=True, append_images=frames[1:], duration=ms, loop=0)
    return out.getvalue()


def gif_that_stands_still() -> bytes:
    """Two frames of one picture. An encoder joins such frames, so the one is written twice."""
    one = gif_bytes("red")
    frame = one[one.index(b"\x21\xf9\x04"):-1]
    return one[:-1] + frame + one[-1:]


def without_range(answer: object) -> str:
    """A graph answer without the range it searched, which ends now and changes by the minute."""
    text, found = re.subn(r"\S+T\d\d:\d\d\S* to \S+T\d\d:\d\d\S*", "", str(answer))
    assert found == 1
    return text
