"""A database address is read as the drivers read it, and one that cannot be is refused without
repeating any of it."""

from __future__ import annotations

import ssl
import traceback

import pytest

from nora.app import cli
from nora.infra.sql import engine
from nora.infra.sql.engine import (
    DatabaseRefusedError,
    create_readonly_sql_engine,
    create_sql_engine,
    create_sync_engine,
    database_address,
    listen_dsn,
)

START = "postgresql+asyncpg://nora:"
MALFORMED = [
    f"{START}hunter2@db:54x2/nora",       # a port that is no number
    f"{START}hunter2",                    # no server at all
    f"{START}hunter2/nora",
    f"{START}123456/nora",                # the password read as a port out of range
    "nora:hunter2@db/nora",               # no scheme
    f"{START}open@hunter2@db:5432/nora",  # an unencoded @: its tail read as the server
    f"{START}open@db/hunter2@db/nora",    # as the database
    f"{START}open@db?hunter2=1@db/nora",  # as a parameter
    f"{START}open@db?x=hunter2@db/nora",
]


@pytest.mark.parametrize("make", [
    create_sql_engine, create_readonly_sql_engine, create_sync_engine, listen_dsn])
@pytest.mark.parametrize("url", MALFORMED)
def test_a_malformed_address_is_refused_in_fixed_words(make, url):
    with pytest.raises(DatabaseRefusedError) as refusal:
        make(url)
    told = "".join(traceback.format_exception(refusal.value))
    assert "hunter2" not in told and "123456" not in told


@pytest.mark.parametrize("url", MALFORMED)
async def test_a_command_given_a_malformed_address_says_so_without_it(url, capsys):
    from nora.__main__ import build_parser

    args = build_parser().parse_args(
        ["snapshot", "--at", "2026-09-27T14:00:00+08:00", "--source", url])
    assert await cli.execute(args) == 1
    told = capsys.readouterr()
    assert told.err.startswith("error: the database address")
    assert "hunter2" not in told.err + told.out and "123456" not in told.err + told.out
    assert cli._redacted(url) == "the PostgreSQL record store"


@pytest.mark.parametrize(("login", "password"), [
    ("nora:a?sslmode", "a?sslmode"),
    ("nora:a?b=c&sslmode=require", "a?b=c&sslmode=require"),
    ("nora:a&ssl=disable", "a&ssl=disable"),
    ("nora:a#b/c", "a#b/c"),
    ("nora@server:a?sslrootcert=", "a?sslrootcert="),
])
def test_a_password_that_reads_like_a_setting_is_only_a_password(login, password):
    address = database_address(f"postgresql+asyncpg://{login}@db/nora?application_name=x")
    assert (address.password, address.host, address.database) == (password, "db", "nora")
    assert dict(address.query) == {"application_name": "x"}


def test_an_empty_parameter_is_seen_behind_a_login_that_holds_its_marks():
    with pytest.raises(DatabaseRefusedError, match="sslmode=verify-full"):
        database_address("postgresql+asyncpg://nora@server:a?b@db/nora?sslmode=")


def test_a_hash_does_not_hide_the_server_check_in_the_databases_name():
    with pytest.raises(DatabaseRefusedError, match="%23"):
        database_address("postgresql+asyncpg://nora:generated@db/nora#sslmode=verify-full")


def test_the_synchronous_engine_takes_no_option_that_could_replace_the_check():
    with pytest.raises(TypeError, match="connect_args"):
        create_sync_engine("postgresql+asyncpg://nora:generated@db/nora",
                           connect_args={"sslmode": "disable"})


def test_the_systems_authorities_are_found_by_a_python_built_elsewhere(monkeypatch, tmp_path):
    found = tmp_path / "ca-certificates.crt"
    found.write_text("generated")
    paths = ssl.get_default_verify_paths()._replace(cafile=None)
    monkeypatch.setattr(ssl, "get_default_verify_paths", lambda: paths)
    monkeypatch.setattr(engine, "_SYSTEM_AUTHORITIES", (str(tmp_path / "absent"), str(found)))
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    address = f"{START}hunter2@db/nora?sslmode=verify-full"
    assert database_address(address).query["sslrootcert"] == str(found)

    monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "gone.pem"))
    with pytest.raises(DatabaseRefusedError, match="no certificate authorities found"):
        database_address(address)
