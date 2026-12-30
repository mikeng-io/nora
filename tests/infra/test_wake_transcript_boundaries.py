"""Exercise the transcript and roster read boundaries through a unit wake."""

from datetime import timedelta

import pytest

from nora.domain.identity import room_handle
from nora.domain.lineage import UNRESOLVED
from nora.memory import WakeClosed
from nora.testing.records import FakeRosterSource
from tests.infra.test_retrieval_scope import AT, OTHER, OTHER_ROOM, PERSON, ROOM
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_wake_runner import (
    WakeModel,
    _prompt_blocks,
    _stored_message,
    _two_room_inputs,
    claim,
    observation,
    runner,
)


@pytest.mark.parametrize("degraded", [False, True], ids=["unavailable", "degraded"])
async def test_a_unit_transcript_survives_a_limited_roster(scenario, degraded):
    stimuli = await _two_room_inputs(scenario)
    roster = FakeRosterSource(groups={ROOM: (frozenset({PERSON}),)})
    tagger = scenario.persons.by_person[OTHER] if degraded else None
    model = WakeModel([])
    wake = runner(scenario, model, roster=roster, tagger=tagger)
    assert await wake.run(claim(*stimuli)) == WakeClosed()
    prompt = _prompt_blocks(model)
    reference = room_handle(f"signal:{OTHER_ROOM}")
    members = prompt.find(f"members/rm[@id='{reference}']")
    assert members is not None and members.get("status") == "unavailable"
    other = prompt.find(f"transcript/rm[@id='{reference}']")
    claimed = other.find("m[@cite='second-new']")
    assert claimed is not None and claimed.text == "New second room."
    assert "Earlier second room." in [line.text for line in other.findall("m")]
    assert prompt.find("transcript/rm[@status]") is None


@pytest.mark.parametrize("restriction", ["tombstoned", "unresolved"])
async def test_a_unit_transcript_withholds_restricted_rows(scenario, restriction):
    fields = ({"state": "tombstoned"} if restriction == "tombstoned" else
              {"lineage": [[UNRESOLVED, None, None]]})
    earlier = AT - timedelta(minutes=2)
    await _stored_message(scenario, "keep-earlier", "Earlier fixture context.", at=earlier,
                          lineage=[["legacy malformed entry"]])
    await _stored_message(scenario, "withhold", "Restricted fixture context.", at=earlier, **fields)
    await _stored_message(scenario, "keep-new", "Claimed fixture context.")
    model = WakeModel([])
    assert await runner(scenario, model).run(claim(observation("keep-new"))) == WakeClosed()
    transcript = _prompt_blocks(model).find("transcript")
    assert [line.text for line in transcript.findall("rm/m")] == [
        "Earlier fixture context.", "Claimed fixture context.",
    ]
    assert "Restricted fixture context." not in [line.text for line in transcript.iter("m")]


async def test_a_unit_wake_has_no_synthetic_room_profile(scenario):
    await _stored_message(scenario, "profile-trigger", "Claimed fixture context.")
    model = WakeModel([])
    assert await runner(scenario, model).run(claim(observation("profile-trigger"))) == WakeClosed()
    profiles = _prompt_blocks(model).findall(".//profile")
    named = [profile.get("subject_id") for profile in profiles]
    assert ("nora:nora", "you") in {(p.get("subject_id"), p.get("kind")) for p in profiles}
    assert all(named) and len(named) == len(set(named))
