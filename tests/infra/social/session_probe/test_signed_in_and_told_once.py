"""What the hourly own read says of a session, and how often a finding is told."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest

from nora.infra.social.session_probe.runner import RunResult
from tests.infra.social.session_probe.test_probe import CHROME_SID, NOW, make
from tests.infra.social.session_probe.test_probe import bridge_dir as bridge_dir
from tests.infra.social.session_probe.test_probe import world as world


@pytest.mark.parametrize(("site", "answer"), [
    ("twitter", RunResult(77, "", "code: AUTH_REQUIRED\n"
                          "message: Could not detect the logged-in Twitter/X profile link")),
    ("twitter", RunResult(77, "", "HTTP 429 Too Many Requests: not logged in")),
    ("twitter", RunResult(1, "", "HTTP 404: HomeLatestTimeline fetch failed")),
    ("twitter", RunResult(0, "[]")),
    ("twitter", RunResult(0, "not json")),
    ("linkedin", RunResult(77, "", "LinkedIn /voyager/api/me 200 but miniProfile missing")),
    ("linkedin", RunResult(69, "", "Browser Bridge is not connected")),
], ids=["page-changed", "rate-limited", "endpoint-moved", "empty", "garbled", "answer-changed",
        "no-browser"])
def test_a_read_that_cannot_tell_is_an_error_never_signed_out(
    world, bridge_dir, tmp_path, site, answer,
):
    world.own_read[site] = answer
    p, _ = make(world, bridge_dir, tmp_path)
    verdict, rec = p.run_once()
    assert (verdict, rec["live"][{"twitter": "x"}.get(site, site)]) == ("ERROR", "error")
    assert [m.network for m in world.sent] == ["probe"]


@pytest.mark.parametrize(("site", "answer"), [
    ("twitter", RunResult(1, "", "HTTP 401: HomeLatestTimeline fetch failed")),
    ("linkedin", RunResult(77, "", "LinkedIn /voyager/api/me HTTP 401")),
])
def test_the_sites_own_refusal_is_signed_out(world, bridge_dir, tmp_path, site, answer):
    world.own_read[site] = answer
    p, _ = make(world, bridge_dir, tmp_path)
    assert p.run_once()[0] == "FAIL"
    assert [(m.network, m.reason) for m in world.sent] == [
        ({"twitter": "x"}.get(site, site), "live_check_logged_out")]


def test_an_own_read_whose_data_holds_401_is_signed_in(world, bridge_dir, tmp_path):
    world.own_read["twitter"] = RunResult(0, '[{"text": "HTTP 401"}]')
    p, _ = make(world, bridge_dir, tmp_path)
    assert p.run_once()[1]["live"]["x"] == "logged_in"


def test_a_refused_session_is_told_once_until_it_was_seen_signed_in(world, bridge_dir, tmp_path):
    p, _ = make(world, bridge_dir, tmp_path)
    refused = RunResult(1, "", "HTTP 401: HomeLatestTimeline fetch failed")
    told = []
    for hour, answer in enumerate([refused, refused, RunResult(1, "", "boom"), refused,
                                   RunResult(0, '[{"id": "1"}]'), refused]):
        world.own_read["twitter"] = answer
        for minutes in (0, 10):  # The run between two reads knows nothing new.
            world.now = NOW + timedelta(hours=20 * hour, minutes=minutes)
            told += [(hour, a) for a in p.run_once()[1]["alerts_sent"] if a.startswith("x:")]
    assert told == [(0, "x:live_check_logged_out"), (5, "x:live_check_logged_out")]


def test_a_blind_run_does_not_end_a_told_finding(world, bridge_dir, tmp_path):
    (bridge_dir / "cookies.json").write_text(json.dumps({"sessionid": CHROME_SID}))
    p, _ = make(world, bridge_dir, tmp_path)
    told = []
    for step, session in enumerate(["logged_out", "nonsense", "logged_out", "authenticated",
                                    "logged_out"]):
        world.health = json.dumps({"session": session})
        world.now = NOW + timedelta(minutes=10 * step)
        told += [(step, a) for a in p.run_once()[1]["alerts_sent"] if a.startswith("instagram:")]
    reason = "instagram:bridge_logged_out_same_cookie"
    assert told == [(0, reason), (4, reason)]


def test_every_failed_measurement_is_written_so_the_rule_can_count_a_blind_probe(
    world, bridge_dir, tmp_path,
):
    world.own_read["twitter"] = RunResult(69, "", "Browser Bridge is not connected")
    p, _ = make(world, bridge_dir, tmp_path)
    for hour in range(6):
        world.now = NOW + timedelta(hours=hour, minutes=hour)
        p.run_once()
    assert [m.reason for m in world.sent] == ["live_check_error:x"] * 6
