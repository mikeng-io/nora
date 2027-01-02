"""The zone that the write path gets while the graph's reads are still told Hong Kong."""

from __future__ import annotations

from types import SimpleNamespace

from nora.app import composition_pipelines
from nora.doctrine.loader import Doctrine
from nora.domain.time_text import HER_ZONE


def test_what_is_written_is_read_by_the_zone_of_the_graphs_reads(monkeypatch) -> None:
    """With another zone set, a day written in it would be read back as an hour or as another
    day. Only a claim's support and an event, which followed the setting before, follow it."""
    for part in ("build_graph_lesson_check", "learned_skill_rules", "face_references"):
        monkeypatch.setattr(composition_pipelines, part, lambda *_: None)
    cfg = SimpleNamespace(
        cognition=SimpleNamespace(timezone="America/New_York", intention_events=False),
        doctrine=SimpleNamespace(canary="generated-canary"))
    given = composition_pipelines.build_graph_admission(
        SimpleNamespace(admission=lambda *_, **given: given), None, cfg, None, None, None, None,
        SimpleNamespace(get=lambda **_: Doctrine((), "", "", "fixture", "", 0)), False, None, None,
        None, skills=None, who_is_there=None)  # type: ignore[arg-type]
    assert given["zone"] == HER_ZONE
    assert given["counted_by"].key == "America/New_York"
