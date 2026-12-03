"""The session probe emits the fields its logs-based alert queries."""

from datetime import UTC, datetime, timedelta

import pytest

from nora.infra.social.session_probe.alerts import LogSink
from nora.infra.social.session_probe.cookies import ChromeCookie
from nora.infra.social.session_probe.probe import Probe, ProbeConfig
from nora.infra.social.session_probe.runner import RunResult


@pytest.mark.parametrize("alert", [True, False])
def test_alert_fields_are_log_attributes(caplog, tmp_path, alert):
    now = datetime(2026, 1, 1, tzinfo=UTC)
    expires = now + timedelta(days=100)
    cookies = [
        ChromeCookie(".instagram.com", "sessionid", "generated-ig", now, expires),
        ChromeCookie(".linkedin.com", "li_at", "generated-linkedin", now, expires),
    ]
    if not alert:
        cookies.append(ChromeCookie(".x.com", "auth_token", "generated-x", now, expires))

    def run(argv, _timeout, _stdin):
        if argv[:2] == ["docker", "exec"]:
            return RunResult(0, '{"session":"authenticated","connected":true}')
        assert argv[4:] == ["whoami", "-f", "json"]
        return RunResult(0, "{}")

    cfg = ProbeConfig(bridge_dir=tmp_path, state_file=tmp_path / "probe.jsonl")
    cfg.cookies_json.write_text('{"sessionid":"generated-ig"}')
    probe = Probe(cfg, read_chrome=lambda: cookies, run=run, sink=LogSink(), now=lambda: now)
    verdict, data = probe.run_once()
    assert data["bridge_session"] == "authenticated"
    assert verdict == ("FAIL" if alert else "PASS")
    alert_records = [record for record in caplog.records if hasattr(record, "alert")]
    assert bool(alert_records) is alert
    if alert:
        (record,) = alert_records
        assert record.alert == "chrome_session_missing"
        assert record.network == "x"
        assert record.summary
