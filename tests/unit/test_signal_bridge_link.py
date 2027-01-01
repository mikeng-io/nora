"""`signal-bridge --link`, and the account the bridge runs where SIGNAL_ACCOUNT names none
(docs/design/platform/README.md «Without an account»)."""

from __future__ import annotations

import contextlib
import importlib.util
import json
import logging
import os
import pty
import stat
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

WRAPPER = Path(__file__).resolve().parents[2] / "deploy" / "signal-bridge" / "wrapper.py"
ADDRESS = "sgnl://linkdevice?uuid=generated&pub_key=generated"
ONE, OTHER = "+85290000123", "+85290000145"
#: signal-cli's `link`: the address, then a wait for the phone, then the whole number.
SIGNAL_CLI = f"""#!{sys.executable}
import json, os, sys, time
home = {{home!r}}
json.dump(sys.argv[1:], open(os.path.join(home, "asked.json"), "w"))
if sys.stdin.isatty() and sys.stdout.isatty():
    print("[QR code]")
print({ADDRESS!r}, flush=True)
if {{fails!r}}:
    sys.exit({{fails!r}})
late = time.monotonic() + 30
while {{waits}} and not os.path.exists(os.path.join(home, "scanned")):
    if time.monotonic() > late:
        sys.exit("nobody saw the address")
    time.sleep(0.01)
os.makedirs(os.path.join(home, "signal-cli", "data"), exist_ok=True)
json.dump({{kept}}, open(os.path.join(home, "signal-cli", "data", "accounts.json"), "w"))
print("Associated with: {ONE}", flush=True)
"""


def _kept(*numbers: str | None, environment: str | None = "LIVE") -> dict:
    """accounts.json as signal-cli 0.14.7 writes it."""
    return {"accounts": [{"path": str(100000 + at), "environment": environment, "number": number,
                          "uuid": None} for at, number in enumerate(numbers)], "version": 2}


@pytest.fixture
def wrapper(monkeypatch, tmp_path) -> ModuleType:
    spec = importlib.util.spec_from_file_location("_signal_link_entry", WRAPPER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.delenv("SIGNAL_ACCOUNT", raising=False)
    monkeypatch.setattr(module, "SIGNAL_CLI", str(tmp_path / "signal-cli-stub"))
    return module


def _signal_cli(home: Path, *, fails: str = "", waits: bool = False,
                kept: dict | None = None) -> None:
    """One that `fails` says so on stderr; one that `waits` ends once `scanned` is there."""
    path = home / "signal-cli-stub"
    path.write_text(SIGNAL_CLI.format(
        home=str(home), fails=fails, waits=waits, kept=kept or _kept(ONE)))
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def _write(home: Path, text: str) -> None:
    folder = home / "signal-cli" / "data"
    folder.mkdir(parents=True)
    (folder / "accounts.json").write_text(text)


def _linking(home: Path, **streams: int) -> subprocess.Popen[bytes]:
    """`--link` as a process of its own."""
    start = ("import runpy, sys; wrapper = runpy.run_path(sys.argv[1]); "
             "wrapper['link'].__globals__['SIGNAL_CLI'] = sys.argv[2]; "
             "wrapper['main'](['--link'])")
    return subprocess.Popen(  # noqa: S603
        [sys.executable, "-c", start, str(WRAPPER), str(home / "signal-cli-stub")],
        env={**os.environ, "XDG_DATA_HOME": str(home)}, **streams)


def _ended(wrapper: ModuleType, *words: str) -> object:
    with pytest.raises(SystemExit) as ended:
        wrapper.main(words)
    return ended.value.code


# ── linking ─────────────────────────────────────────────────────────────────────────────────────

def test_link_shows_the_address_and_says_that_the_account_is_saved(
    wrapper, tmp_path, monkeypatch, capfd, caplog,
):
    def never(*_args, **_kwargs):
        raise AssertionError("linking started the bridge")

    for name in ("supervise", "setup_logging", "start_tracing_from_environment", "start_database"):
        monkeypatch.setattr(wrapper, name, never)
    caplog.set_level(logging.DEBUG)
    _signal_cli(tmp_path)

    assert _ended(wrapper, "--link") == 0

    said = capfd.readouterr()
    assert said.out.splitlines()[0] == ADDRESS
    assert "ends in 0123" in said.out and "nora up" in said.out
    assert ONE not in said.out + said.err
    assert ADDRESS not in said.err + caplog.text
    assert json.loads((tmp_path / "asked.json").read_text()) == [
        "--scrub-log", "link", "-n", "Nora"]


def test_link_with_a_second_account_asks_for_the_number_of_hers(wrapper, tmp_path, capfd):
    _signal_cli(tmp_path, kept=_kept(ONE, OTHER))
    assert _ended(wrapper, "--link", "--device-name", "諾拉 at home") == 0
    said = capfd.readouterr().out
    assert "0123, 0145" in said and "SIGNAL_ACCOUNT" in said
    assert json.loads((tmp_path / "asked.json").read_text())[-1] == "諾拉 at home"


@pytest.mark.parametrize("stub", [
    pytest.param({"fails": "Link request timed out, please try again."}, id="signal-cli-fails"),
    pytest.param({"kept": _kept()}, id="no-account-is-saved"),
])
def test_link_that_saved_no_account_ends_with_an_error(wrapper, tmp_path, capfd, caplog, stub):
    _signal_cli(tmp_path, **stub)
    assert _ended(wrapper, "--link") == 1
    said = capfd.readouterr()
    assert "Saved" not in said.out and "Signal linking did not succeed." in said.err
    assert ADDRESS not in said.err + caplog.text


def test_a_number_that_signal_cli_says_on_stderr_is_shown_by_its_end_alone(
    wrapper, tmp_path, capfd,
):
    _signal_cli(tmp_path, fails=f'The user {ONE} already exists\nDelete "{ONE}" first.')
    assert _ended(wrapper, "--link") == 1
    said = capfd.readouterr()
    assert ONE not in said.out and ONE not in said.err
    assert "The user …0123 already exists" in said.out


def test_the_address_is_shown_while_signal_cli_still_waits_for_the_phone(tmp_path):
    _signal_cli(tmp_path, waits=True)
    with _linking(tmp_path, stdout=subprocess.PIPE) as linking:
        assert linking.stdout is not None
        assert linking.stdout.readline().decode().strip() == ADDRESS
        (tmp_path / "scanned").touch()
        rest = linking.stdout.read().decode()
    assert linking.returncode == 0 and "ends in 0123" in rest


@pytest.mark.parametrize("name", ["", "  ", "two\nlines", "bell\a", "n" * 65, "\udcff", "-n"])
def test_a_device_name_that_is_none_is_refused(wrapper, tmp_path, name):
    _signal_cli(tmp_path)
    assert _ended(wrapper, "--link", f"--device-name={name}") == 2
    assert not (tmp_path / "asked.json").exists()


def test_a_terminal_gets_the_qr_code_that_signal_cli_draws(tmp_path):
    _signal_cli(tmp_path)
    ours, its = pty.openpty()
    said = b""
    with _linking(tmp_path, stdin=its, stdout=its) as linking:
        os.close(its)
        with contextlib.suppress(OSError):  # how Linux says that the other end has closed
            while read := os.read(ours, 4096):
                said += read
    os.close(ours)
    assert linking.returncode == 0
    assert said.decode().splitlines()[:2] == ["[QR code]", ADDRESS]


# ── which account the bridge runs ───────────────────────────────────────────────────────────────

@pytest.fixture
def started(wrapper, monkeypatch) -> list[str | None]:
    """The account of each bridge that was begun; None for one that waits, not set up."""
    begun: list[str | None] = []

    async def run(cfg) -> None:
        begun.append(cfg.signal_account)

    async def waits(platform, **_kwargs) -> None:
        begun.append(None)

    monkeypatch.setattr(wrapper, "run", run)
    monkeypatch.setattr(wrapper, "serve_not_set_up", waits)
    monkeypatch.setattr(wrapper, "services_from_env", lambda _env: None)
    for name, value in {
        "NORA_BRIDGE_ACCOUNT_KEY": "acct-1", "NORA_BRIDGE_JOURNAL": "/nowhere/journal.jsonl",
        "NORA_BRIDGE_CORRELATION_KEY": "ab" * 32, "DATABASE_URL": "postgresql+asyncpg://n@db/n",
        "NORA_BRIDGE_INTAKE_URL": "http://127.0.0.1:1", "NORA_BRIDGE_INTAKE_CREDENTIAL": "x",
    }.items():
        monkeypatch.setenv(name, value)
    return begun


async def _supervised(wrapper: ModuleType, started: list[str | None]) -> str | None:
    try:
        await wrapper.supervise()
    except SystemExit as ended:  # a bridge that ran and ended by itself
        assert ended.code == 1
    assert len(started) == 1
    return started[0]


@pytest.mark.parametrize("given", [None, ""])
@pytest.mark.parametrize("kept", [
    pytest.param(_kept(ONE), id="one"),
    pytest.param(_kept(ONE, environment=None), id="from-an-older-signal-cli"),
    pytest.param(_kept(None, ONE), id="one-that-was-replaced-beside-it"),
])
async def test_the_one_linked_account_is_run(wrapper, started, monkeypatch, tmp_path, given, kept):
    if given is not None:
        monkeypatch.setenv("SIGNAL_ACCOUNT", given)
    _write(tmp_path, json.dumps(kept))
    assert await _supervised(wrapper, started) == ONE


@pytest.mark.parametrize("text", [
    pytest.param(None, id="no-file"),
    pytest.param(json.dumps(_kept()), id="no-account"),
    pytest.param(json.dumps(_kept("not a number")), id="no-number"),
    pytest.param(json.dumps(_kept(ONE, environment="STAGING")), id="signals-test-servers"),
    pytest.param("{", id="no-json"),
    pytest.param("[]", id="another-shape"),
    pytest.param('{"accounts": [7]}', id="another-entry"),
])
async def test_without_a_linked_account_the_bridge_waits(wrapper, started, tmp_path, text):
    if text is not None:
        _write(tmp_path, text)
    assert await _supervised(wrapper, started) is None


async def test_of_two_linked_accounts_none_is_guessed(wrapper, started, tmp_path, caplog):
    _write(tmp_path, json.dumps(_kept(ONE, OTHER)))
    assert await _supervised(wrapper, started) is None
    assert "SIGNAL_ACCOUNT" in caplog.text
    assert ONE not in caplog.text and OTHER not in caplog.text


@pytest.mark.parametrize("numbers", [(), (ONE,), (ONE, OTHER)])
async def test_the_account_that_is_named_always_wins(
    wrapper, started, monkeypatch, tmp_path, numbers,
):
    monkeypatch.setenv("SIGNAL_ACCOUNT", "+85290000167")
    _write(tmp_path, json.dumps(_kept(*numbers)))
    assert await _supervised(wrapper, started) == "+85290000167"


def test_the_log_hides_the_bridges_key_where_no_account_is_named(wrapper, started):
    assert "ab" * 32 in wrapper._bootstrap_secrets()
