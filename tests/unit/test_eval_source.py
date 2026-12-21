"""A run reads the newest immutable eval clone unless it names one.

`--source-url`, then `NORA_EVAL_SOURCE_URL`, then the clone `latest-source-db`
points at, then `nora_eval`. Whatever is chosen must be a clone (`*_eval`), and
a malformed pointer refuses rather than falling back to an older source.
"""

from __future__ import annotations

import stat

import pytest
from sqlalchemy.engine import make_url

from evals import source
from evals.cli import eval_parser
from nora.subject.sandbox_lock import source_db_lock

_CLONE = "nora_20261221_101500_eval"


@pytest.fixture
def deployment(tmp_path, monkeypatch):
    monkeypatch.delenv("POSTGRES_PASSWORD", raising=False)
    monkeypatch.delenv("NORA_EVAL_SOURCE_URL", raising=False)
    directory = tmp_path / "deployment"
    directory.mkdir()
    (directory / ".env").write_text("POSTGRES_PASSWORD=synthetic-secret\n")
    return directory


def test_the_default_source_is_the_clone_the_pointer_names(deployment):
    assert make_url(source.source_url_for("", deployment)).database == source.EVAL_CLONE
    pointer = source.write_pointer(_CLONE)
    assert stat.S_IMODE(pointer.stat().st_mode) == 0o600
    assert stat.S_IMODE(pointer.parent.stat().st_mode) == 0o700
    parsed = make_url(source.source_url_for("", deployment))
    assert (parsed.host, parsed.port, parsed.database, parsed.password) == (
        "127.0.0.1", 5435, _CLONE, "synthetic-secret")


@pytest.mark.parametrize("name", ["nora", "nora_backfill_1", "NORA_X_EVAL", "x;drop_eval",
                                  "nora_" + "x" * 40 + "_eval"])
def test_a_pointer_that_names_no_clone_refuses(deployment, name):
    with pytest.raises(ValueError, match="not an eval clone"):
        source.write_pointer(name)
    assert not source.state_dir().exists()
    (source.state_dir()).mkdir(parents=True, exist_ok=True)
    (source.state_dir() / source.POINTER).write_text(name + "\n")
    with pytest.raises(ValueError, match="not an eval clone"):
        source.source_url_for("", deployment)


@pytest.mark.parametrize("bad", ["", "nora", "nora_backfill_1", "nora_eval", "a';drop_eval"])
def test_refresh_script_drop_retired_refuses_non_versioned_names(bad):
    import subprocess
    from pathlib import Path

    script = Path(__file__).resolve().parents[2] / "scripts" / "refresh_eval_clone.sh"
    result = subprocess.run(  # noqa: S603 -- fixed repo script, rejected input probe
        ["bash", str(script), "--drop-retired", bad],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 2
    assert "not a versioned eval clone" in result.stderr


@pytest.mark.parametrize("bad_url", ["http://127.0.0.1:8092?", "http://127.0.0.1:8092#"])
def test_plain_upstream_rejects_empty_query_or_fragment_delimiter(bad_url):
    from nora.subject.embedder_dependency import plain_upstream

    with pytest.raises(ValueError, match="plain http\\(s\\) upstream"):
        plain_upstream(bad_url)


def test_a_stated_source_wins_over_the_environment_and_the_pointer(deployment, monkeypatch):
    source.write_pointer(_CLONE)
    env_url = "postgresql+asyncpg://u:p@h/env_eval"
    monkeypatch.setenv("NORA_EVAL_SOURCE_URL", env_url)
    args = eval_parser().parse_args(["no_trigger"])
    assert source.source_url_for(args.source_url, deployment) == env_url
    flag_url = "postgresql+asyncpg://u:p@h/flag_eval"
    args = eval_parser().parse_args(["no_trigger", "--source-url", flag_url])
    assert source.source_url_for(args.source_url, deployment) == flag_url
    with pytest.raises(ValueError, match="not a clone"):
        source.source_url_for("postgresql+asyncpg://u:p@h/nora", deployment)


def test_dropping_a_clone_waits_for_no_reader(tmp_path):
    ran = tmp_path / "ran"
    command = ["exclusive", _CLONE, "--", "touch", str(ran)]
    with source_db_lock(source.deploy_url(_CLONE, "any-password")):
        assert source.main(command) == 75
    assert not ran.exists()
    assert source.main(command) == 0
    assert ran.exists()
    assert source.main(["exclusive", "nora", "--", "true"]) == 2  # production is never a clone
