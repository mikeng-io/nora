"""What the own read says of a session, and how often a finding is told."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest

from nora.infra.social.session_probe.__main__ import config_from_env
from nora.infra.social.session_probe.runner import RunResult
from tests.infra.social.session_probe.test_probe import CHROME_SID, NOW, jar, make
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
    assert world.ended == [("x", "live_check_logged_out")]


def test_an_open_finding_is_written_again_every_week(world, bridge_dir, tmp_path):
    p, _ = make(world, bridge_dir, tmp_path, chrome=jar(x=False))
    told = []
    for day in range(16):
        world.now = NOW + timedelta(days=day)
        told += [day for a in p.run_once()[1]["alerts_sent"] if a.startswith("x:")]
    assert (told, world.ended) == ([0, 7, 14], [])


def test_what_an_older_probe_told_ends_without_being_told_again(world, bridge_dir, tmp_path):
    p, cfg = make(world, bridge_dir, tmp_path, chrome=jar(li=False))
    cfg.state_file.parent.mkdir(parents=True)
    cfg.state_file.write_text(json.dumps({"carry": {"last_alerts": {
        key: NOW.isoformat() for key in (
            "x:live_check_logged_out", "linkedin:chrome_session_missing",
            "probe:live_check_error:x")}}}) + "\n")
    p.run_once()
    assert (world.sent, world.ended) == ([], [("x", "live_check_logged_out")])


def test_what_an_older_probe_told_long_ago_does_not_silence_a_new_finding(
    world, bridge_dir, tmp_path,
):
    p, cfg = make(world, bridge_dir, tmp_path, chrome=jar(x=False))
    cfg.state_file.parent.mkdir(parents=True)
    cfg.state_file.write_text(json.dumps({"carry": {"last_alerts": {
        "x:chrome_session_missing": (NOW - timedelta(hours=14)).isoformat()}}}) + "\n")
    p.run_once()
    assert [(m.network, m.reason) for m in world.sent] == [("x", "chrome_session_missing")]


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


def test_a_cookie_that_goes_missing_again_is_told_while_the_bridge_is_unreadable(
    world, bridge_dir, tmp_path,
):
    world.health = "nonsense"
    told = []
    for step, present in enumerate([False, False, True, False]):
        p, _ = make(world, bridge_dir, tmp_path, chrome=jar(x=present))
        world.now = NOW + timedelta(minutes=10 * step)
        told += [(step, a) for a in p.run_once()[1]["alerts_sent"] if a.startswith("x:")]
    assert told == [(0, "x:chrome_session_missing"), (3, "x:chrome_session_missing")]


def test_a_disconnected_bridge_is_told_once_across_a_run_that_could_not_reach_it(
    world, bridge_dir, tmp_path,
):
    (bridge_dir / "cookies.json").write_text(json.dumps({"sessionid": CHROME_SID}))
    p, _ = make(world, bridge_dir, tmp_path)
    down = '{"session":"authenticated","connected":false}'
    told = []
    for step, health in enumerate([down, down, "nonsense", down, down,
                                   '{"session":"authenticated","connected":true}', down, down]):
        world.health = health
        world.now = NOW + timedelta(minutes=10 * step)
        told += [step for a in p.run_once()[1]["alerts_sent"] if a.startswith("instagram:")]
    assert told == [1, 7]


def test_after_an_answer_the_next_read_waits_for_half_a_day(world, bridge_dir, tmp_path):
    p, _ = make(world, bridge_dir, tmp_path)
    world.own_read["twitter"] = RunResult(69, "", "Browser Bridge is not connected")
    read_at = []
    for hour in range(16):
        if hour == 2:
            world.own_read.clear()
        world.now = NOW + timedelta(hours=hour)
        if "x" in p.run_once()[1]["live"]:
            read_at.append(hour)
    assert read_at == [0, 1, 2, 14]


def test_with_the_others_in_the_accounts_sandbox_it_looks_at_instagram_alone(
    world, bridge_dir, tmp_path,
):
    """X and LinkedIn are gone from this browser then, which is no finding of this probe."""
    world.health = '{"session":"authenticated"}'
    networks = config_from_env({"NORA_PROBE_NETWORKS": "instagram"}).networks
    probe, _ = make(world, bridge_dir, tmp_path, chrome=jar(x=False, li=False), networks=networks)
    assert probe.run_once()[0] == "PASS"
    assert world.read_sites() == [] and world.sent == []
    probe, _ = make(world, bridge_dir, tmp_path, chrome=jar(ig=None, x=False, li=False),
                    networks=networks)
    probe.run_once()
    assert [m.network for m in world.sent] == ["instagram"]
    for wrong in ("x", "", "instagram,facebook"):
        with pytest.raises(ValueError, match="NORA_PROBE_NETWORKS"):
            config_from_env({"NORA_PROBE_NETWORKS": wrong})
