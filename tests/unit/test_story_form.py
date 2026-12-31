"""An invented story's form: what is refused, what is never opened, and what is derived of it."""

from __future__ import annotations

import copy
import hashlib
import io
import json
import tomllib
from datetime import datetime
from itertools import pairwise
from pathlib import Path

import pytest
import yaml
from yarl import URL

from evals.case import load_corpus
from evals.stories import corpora
from evals.story_stimulus import outside_bytes, outside_of, world_of
from nora.domain.presence import WireState
from nora.subject.story import StoryError, load_story
from nora.subject.story_places import STILL_MS, Looks, Phones
from nora.subject.story_unit import bridge_files, identity_toml, policy_toml
from tests.fixtures.story_pair import EVENTS, MARK, STORY, write_pair


@pytest.fixture
def story(tmp_path):
    """The sample, changed: `head` edits story.yaml, `events` the list of its events."""
    directory = write_pair(tmp_path / "pair")

    def build(*, head=lambda _: None, events=lambda _: None):
        document, rows = yaml.safe_load(STORY), copy.deepcopy(list(EVENTS))
        head(document)
        events(rows)
        (directory / "story.yaml").write_text(yaml.safe_dump(document))
        (directory / "events.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
        return load_story(directory, outside=outside_bytes)

    return build


def _set(event, **fields):
    def change(rows):
        next(row for row in rows if row["id"] == event).update(fields)
    return change


def _ms(at):
    return int(datetime.fromisoformat(at).timestamp() * 1000)


def test_loading_opens_nothing_that_was_written_for_us(monkeypatch, tmp_path):
    directory = write_pair(tmp_path / "pair")
    opened, real = [], io.open

    def noted(file, *args, **kwargs):
        opened.append(Path(file).name)
        return real(file, *args, **kwargs)

    monkeypatch.setattr(io, "open", noted)
    story = load_story(directory, outside=outside_bytes)
    assert set(opened) == {"story.yaml", "events.jsonl", "outside.yaml"}
    assert MARK not in repr(story)
    assert story.replies == ()
    # Its name from before a story could have replies: the states that were kept of it still fit.
    parts = [(directory / name).read_bytes() for name in ("story.yaml", "events.jsonl",
                                                          "outside.yaml")]
    assert story.digest == hashlib.sha256(
        b"".join(hashlib.sha256(part).digest() for part in parts)).hexdigest()


@pytest.mark.parametrize(("change", "refusal"), [
    (_set("m2", quotes="m5"), r"line 3 \(m2\).quotes: 'm5' is no earlier message"),
    (_set("m2", quotes="d1"), r"line 3 \(m2\).quotes: 'd1' is no earlier message"),
    (_set("m5", quotes="d1"), r"line 9 \(m5\).quotes: d1 was said in another room"),
    (_set("m2", who="nora"), "Nora's own lines are not events"),
    (_set("m2", who="mia"), "'mia' is not among the people"),
    (_set("d1", who="kai"), "kai is not in dm_lou"),
    (_set("m2", at="2026-11-20T09:00:00+08:00"), "is earlier than the event before it"),
    (_set("m2", at="2026-11-20T10:00:20Z"), r"m2\).at"),
    (_set("m2", text=None), "says nothing"),
    (_set("m5", mentions=["mia"]), "'mia' is not in the room"),
    (_set("m5", link={"url": "https://real.test/", "title": "x"}), "under example.com"),
    (_set("m3", picture={"description": "a", "file": "images/m9.png"}), "must be images/m3.png"),
    (_set("m3", picture={"description": "a", "file": "images/m3.png"}), "is no PNG file"),
    (_set("p2", who="lou"), "lou does not share a location"),
    (_set("p2", at="2026-11-20T10:30:00+08:00"), "kai is still somewhere else"),
    (_set("p3", place={"name": "Pier"}), "lacks district, lat, lng"),
    (_set("m2", id="m1"), "the id is used twice"),
    (_set("m2", why="case one"), "has the unknown why"),
])
def test_an_event_that_breaks_the_form_is_named_with_its_line(story, change, refusal):
    with pytest.raises(StoryError, match=refusal):
        story(events=change)


@pytest.mark.parametrize(("change", "refusal"), [
    (lambda d: d["rooms"]["dm_lou"].update(people=["kai", "lou"]),
     "rooms.dm_lou.people: a direct room is one person's with Nora"),
    (lambda d: d["people"]["lou"]["accounts"].clear(), "lou has no signal account"),
    (lambda d: d["people"]["lou"]["accounts"].update(signal="lou"), "is no account id"),
    (lambda d: d["people"]["lou"]["accounts"].update(signal="+85200000001"), "kai's account too"),
    (lambda d: d["decisions"]["d1"].update(watch_until="2026-11-20T11:00:00+08:00"),
     "must be starts < live_until < watch_until <= ends"),
    (lambda d: d["decisions"].update(rain=d["decisions"].pop("d1")),
     "decisions.rain: must be named d1, d2 and so on"),
    (lambda d: d.update(ends="2999-11-20T20:00:00+08:00"),
     "ends: is in the future; a story is over when it is played"),
    (lambda d: d.update(timezone="UTC"), "timezone: must be Asia/Hong_Kong"),
    (lambda d: d.update(case="x"), "has the unknown case"),
])
def test_a_head_that_breaks_the_form_is_refused(story, change, refusal):
    with pytest.raises(StoryError, match=refusal):
        story(head=change)


def test_the_digest_covers_what_is_played_and_nothing_else(story, tmp_path):
    before = story().digest
    (tmp_path / "pair" / "marks.yaml").write_text("other")
    assert story().digest == before
    assert story(events=_set("m2", text="no")).digest != before
    (tmp_path / "pair" / "outside.yaml").write_text("[]")
    assert story().digest != before


def _reply(**changes):
    return {"id": "r1", "room": "table", "who": "lou", "words": [["rain", "落雨"]],
            "after_minutes": 5, "text": "I will look"} | changes


@pytest.mark.parametrize(("change", "refusal"), [
    ({"case": "one"}, "entry 1: has the unknown case"),
    ({"id": "m1"}, r"\(m1\): the id is used twice"),
    ({"room": "hall"}, r"entry 1 \(r1\): 'hall' is not among the rooms"),
    ({"room": "dm_lou", "who": "kai"}, "'kai' is not in dm_lou"),
    ({"who": "nora"}, "'nora' is not in table"),
    ({"words": ["rain"]}, "words: must be one or more groups"),
    ({"words": []}, "words: must be one or more groups"),
    ({"words": [[]]}, "words: must be one or more groups"),
    ({"words": [[" "]]}, "words: must be words"),
    ({"after_minutes": 0}, "after_minutes: must be a whole number of minutes"),
    ({"after_minutes": 1.5}, "after_minutes: must be a whole number of minutes"),
    ({"text": ""}, "text: must be words"),
    ({"from": "2026-11-20T12:00:00Z"}, "from: must be a time with seconds"),
    ({"from": "2026-11-20T12:00:00+08:00", "until": "2026-11-20T12:00:00+08:00"},
     "until: must be after from"),
])
def test_a_reply_that_breaks_the_form_is_named(story, tmp_path, change, refusal):
    (tmp_path / "pair" / "replies.yaml").write_text(yaml.safe_dump([_reply(**change)]))
    with pytest.raises(StoryError, match=refusal):
        story()


def test_replies_are_part_of_what_is_played(story, tmp_path):
    file, before = tmp_path / "pair" / "replies.yaml", story().digest
    digests = set()
    for told in ([_reply()], [_reply(after_minutes=6)]):
        file.write_text(yaml.safe_dump(told))
        assert [reply.id for reply in story().replies] == ["r1"]
        digests.add(story().digest)
    assert len(digests - {before}) == 2
    file.write_text(yaml.safe_dump([_reply(), _reply()]))
    with pytest.raises(StoryError, match="the id is used twice"):
        story()
    file.write_text("")
    with pytest.raises(StoryError, match="must be a list of replies"):
        story()


def test_a_story_is_played_from_the_bytes_that_were_read_once(story, tmp_path):
    images = tmp_path / "pair" / "images"
    images.mkdir()
    picture = b"\x89PNG\r\n\x1a\nread first"
    (images / "m3.png").write_bytes(picture)
    told = story(events=_set("m3", picture={"description": "a", "file": "images/m3.png"}))
    (images / "m3.png").write_bytes(picture + b" and changed")
    (tmp_path / "pair" / "outside.yaml").write_text("[]")
    assert bridge_files(told)["m3"] == picture
    assert len(outside_of(told).entries) == 1


def test_what_the_outside_shows_from_the_cut_on_opens_the_next_part(tmp_path):
    """A wake at the very end of a part is not yet told what begins there: an entry, or a post."""
    told, cut = write_pair(tmp_path / "pair"), "2026-11-20T11:50:00+08:00"
    (told / "outside.yaml").write_text(f"""
- service: web_page
  asks: {{url: "https://sky.example/today"}}
  state: ok
  answer: {{title: Sky today, summary: Clear.}}
  from: "{cut}"
- service: instagram
  asks: {{account: kai.kiln, number: "9000000001"}}
  state: ok
  answer: {{posts: [{{code: KilnOne, posted_at: "{cut}", caption: Fired}}]}}
""")
    made = load_story(told, outside=outside_bytes)
    (tmp_path / "identity.toml").write_text(identity_toml(made))
    parts = []
    for name, corpus in corpora(made, build="a" * 40, k=1).items():
        path = tmp_path / f"{name}.yaml"
        path.write_text(yaml.safe_dump(corpus))
        parts += load_corpus(path, trigger="nora", identity_path=tmp_path / "identity.toml").cases

    def shown(case):
        outside = world_of(case).outside.on(lambda: datetime.fromisoformat(cut))
        page = outside.answer("GET", URL("https://sky.example/today"), b"")
        posts = outside.answer(
            "GET", URL("http://instagram-bridge:18082/accounts/9000000001/items"), b"")
        return isinstance(page, tuple), "KilnOne" in str(posts)

    lived, tried = parts
    assert shown(lived) == (False, False)
    assert shown(tried) == (True, True)


def test_each_state_is_made_once_and_goes_on_from_the_one_before(story):
    """Two decisions of one time share a case, two of one state share the state."""
    times = {"d1": ("10:30", "11:00"), "d2": ("11:50", "12:30"), "d3": ("11:50", "12:30"),
             "d4": ("11:50", "14:00")}
    told = story(head=lambda d: d.update(decisions={
        key: {"case": key, "live_until": f"2026-11-20T{live}:00+08:00",
              "watch_until": f"2026-11-20T{watch}:00+08:00"}
        for key, (live, watch) in times.items()}))
    made = corpora(told, build="a" * 40, k=3)
    live, tried = made["pair-live"], made["pair"]
    assert (live["defaults"]["k"], tried["defaults"]["k"]) == (1, 3)
    first, second = live["cases"]
    states = [case["stimuli"][0]["checkpoint"] for case in (first, second)]
    assert "from_checkpoint" not in first
    assert second["from_checkpoint"] == states[0] != states[1]
    assert second["anchor"]["before_ms"] == _ms("2026-11-20T10:30:00+08:00")
    assert {case["id"]: case["from_checkpoint"] for case in tried["cases"]} == {
        "pair-d1": states[0], "pair-d2-d3": states[1], "pair-d4": states[1]}
    other = corpora(told, build="b" * 40, k=3)["pair-live"]["cases"][0]["stimuli"][0]
    assert other["checkpoint"] != states[0]  # another build of Nora lives it anew


def test_a_phone_tells_where_its_person_is_until_it_is_away(story):
    def away(rows):
        rows.append({**rows[5], "id": "o1", "type": "offline", "place": None,
                     "at": "2026-11-20T12:00:00+08:00", "until": "2026-11-20T13:00:00+08:00"})

    told = story(events=away)
    phones, pier = Phones(told), told.by_id["p3"].places[0]
    there = phones.member("kai", _ms("2026-11-20T11:45:00+08:00"))
    assert there.wire_state is WireState.LIVE
    # Near, never exact, and the same each time it is asked.
    assert 0 < abs(there.lat - pier.lat) + abs(there.lng - pier.lng) < 0.0003
    assert phones.member("kai", _ms("2026-11-20T11:45:00+08:00")) == there
    moving = phones.member("kai", _ms("2026-11-20T11:12:00+08:00"))
    flat = told.by_id["p1"].places[0]
    assert flat.lng < moving.lng < pier.lng and moving.speed_kmh > 0
    assert phones.member("kai", _ms("2026-11-20T12:30:00+08:00")).wire_state is (
        WireState.DISCONNECTED)
    assert phones.member("kai", _ms("2026-11-20T15:30:00+08:00")).wire_state is WireState.NO_FIX
    looks = Looks.of(told).at_ms
    assert max(b - a for a, b in pairwise(looks)) <= STILL_MS


def test_nora_may_speak_unasked_in_every_group_room_of_a_story(story):
    rooms = tomllib.loads(policy_toml(story()))["conversations"]

    assert rooms
    assert all(room["proactive"] for room in rooms)
