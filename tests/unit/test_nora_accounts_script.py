"""`nora-accounts`, the sandbox service on the host, run for real against a stand-in for `sbx`."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "deploy/accounts-sandbox/nora-accounts"
KNOWN = "sha256:" + "a" * 64
NEEDS_BASH = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")

# Keeps the sandbox and its rules in files, and writes down every call.
SBX = """#!/bin/sh
cd "$FAKE" || exit 1
echo "$@" >> calls
case "$1 $2" in
  "ls --json") [ -f broken ] && { echo nonsense; exit 0; }
     [ -f exists ] && echo '{"sandboxes":[{"name":"nora-accounts","status":"running"}]}' \\
       || echo '{"sandboxes":[]}' ;;
  "policy ls") python3 -c 'import json,os
held=open("rules").read().split() if os.path.exists("rules") else []
print(json.dumps({"rules":[{"resource_type":"network","decision":"allow",
"applies_to":"sandbox:nora-accounts","resources":[h]} for h in held]}))' ;;
  "policy allow") echo "$6" >> rules ;;
  "run -d") touch exists ;;
  "rm --force") rm -rf exists rules box; mkdir box ;;
  "exec -e") echo "$ACCOUNTS_RECOGNISER" > given; exec sleep "$(cat lasts)" ;;
  "exec -i") [ -f load.fails ] && exit 1
     sh -c "$(echo "$6" | sed "s#/home/box#$FAKE/box#g")" ;;
  "exec nora-accounts") [ -f save.fails ] && { echo no archive; exit 0; }
     sh -c "$(echo "$5" | sed "s#/home/box#$FAKE/box#g")" ;;
esac
"""


class Host:
    def __init__(self, directory: Path) -> None:
        self.fake, self.bin = directory / "fake", directory / "bin"
        self.state = directory / "state"
        for folder in (self.fake, self.bin):
            folder.mkdir()
        self.program("sbx", SBX)
        (self.fake / "lasts").write_text("1")
        self.program("curl", '#!/bin/sh\necho >> "$FAKE/looks"\n'
                     '[ "$(wc -l < "$FAKE/looks")" -gt "$(cat "$FAKE/answers" || echo 999)" ] ||'
                     ' echo \'{"service": "accountsd", "live": true}\'\n')
        (self.fake / "unit").write_text("inactive")
        self.program("systemctl", '#!/bin/sh\ncat "$FAKE/unit"\n')
        # macOS has no `timeout`; the script's own limits are not what is tested.
        self.program("timeout", '#!/bin/sh\nshift\nexec "$@"\n')
        (directory / "secret.toml").write_text(
            f'[credentials]\nACCOUNTS_SANDBOX_RECOGNISER = "{KNOWN}"\n')
        self.cookies = self.fake / "box/profile/Default/Cookies"
        self.cookies.parent.mkdir(parents=True)
        self.cookies.write_text("session")
        (self.fake / "box/.vnc-password").write_text("password")
        self.env = {
            "PATH": f"{self.bin}:{os.environ['PATH']}", "HOME": str(directory),
            "FAKE": str(self.fake), "NORA_SECRET_FILE": str(directory / "secret.toml"),
            "NORA_ACCOUNTS_STATE_DIR": str(self.state), "NORA_ACCOUNTS_LOOK_SECONDS": "0.2"}

    def program(self, name: str, text: str) -> None:
        (self.bin / name).write_text(text)
        (self.bin / name).chmod(0o755)

    def run(self, *words: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["bash", str(SCRIPT), *words], env=self.env,  # noqa: S603
                              capture_output=True, text=True, timeout=60)

    def calls(self) -> str:
        path = self.fake / "calls"
        return path.read_text() if path.exists() else ""

    def exists(self) -> None:
        (self.fake / "exists").touch()


@pytest.fixture
def host(tmp_path: Path) -> Host:
    return Host(tmp_path)


@NEEDS_BASH
def test_serve_makes_the_sandbox_opens_the_sites_alone_and_ends_with_it(host: Host) -> None:
    done = host.run("serve")
    # It ends when what it started ends, so that the unit starts it again.
    assert done.returncode == 9, done.stderr
    calls = host.calls()
    assert "-p 172.17.0.1:18766:8080" in calls and "5900" not in calls
    rules = (host.fake / "rules").read_text().split()
    assert {"x.com", "*.linkedin.com"} <= set(rules) and "**" not in rules
    assert (host.fake / "given").read_text().strip() == KNOWN
    assert KNOWN not in calls


@NEEDS_BASH
@pytest.mark.parametrize(("answers", "code", "said"), [
    ("2", 9, "silent"), ("0", 8, "did not answer in time")])
def test_serve_ends_when_the_machine_is_silent(
    host: Host, answers: str, code: int, said: str,
) -> None:
    (host.fake / "lasts").write_text("30")
    (host.fake / "answers").write_text(answers)
    host.env["NORA_ACCOUNTS_START_LOOKS"] = "2"
    done = host.run("serve")
    assert done.returncode == code and said in done.stderr


@NEEDS_BASH
def test_the_screen_is_published_where_the_settings_say(host: Host, tmp_path: Path) -> None:
    (tmp_path / ".config").mkdir()
    (tmp_path / ".config/nora-accounts.env").write_text("NORA_ACCOUNTS_SCREEN_IP=192.0.2.1\n")
    host.run("serve")
    assert "-p 192.0.2.1:5903:5900" in host.calls()


@NEEDS_BASH
def test_serve_starts_a_sandbox_that_is_there_again_and_adds_no_rule_twice(host: Host) -> None:
    host.run("serve")
    (host.fake / "calls").unlink()
    host.run("serve")
    assert "stop nora-accounts" in host.calls()
    assert "run -d" not in host.calls() and "policy allow" not in host.calls()


@NEEDS_BASH
def test_an_answer_of_sbx_that_cannot_be_read_makes_no_second_machine(host: Host) -> None:
    (host.fake / "broken").touch()
    assert host.run("serve").returncode == 7
    assert "run -d" not in host.calls()


@NEEDS_BASH
@pytest.mark.parametrize("unit", ["active", ""])
@pytest.mark.parametrize("words", [("save", "file"), ("load", "file"), ("recreate",)])
def test_the_profile_is_left_alone_while_the_browser_runs(
    host: Host, tmp_path: Path, words: tuple[str, ...], unit: str,
) -> None:
    host.exists()
    # An answer that cannot be had, as without a user bus, is no stopped unit either.
    (host.fake / "unit").write_text(unit)
    (tmp_path / "file").touch() if words[0] == "load" else None
    done = host.run(words[0], *(str(tmp_path / word) for word in words[1:]))
    assert done.returncode == 4
    assert "exec" not in host.calls() and "rm" not in host.calls()


@NEEDS_BASH
def test_recreate_carries_the_sessions_over_and_leaves_no_copy(host: Host) -> None:
    host.exists()
    profile = host.cookies.parent
    for folder in ("Service Worker/ScriptCache", "Cache", "Code Cache"):
        (profile / folder).mkdir(parents=True)
        (profile / folder / "data").touch()
    assert host.run("recreate").returncode == 0
    assert "rm --force" in host.calls() and host.cookies.read_text() == "session"
    assert (host.fake / "box/.vnc-password").read_text() == "password"
    # Without its stored script OpenCLI's extension stays silent until a second start.
    assert (profile / "Service Worker/ScriptCache/data").exists()
    assert not (profile / "Cache").exists() and not (profile / "Code Cache").exists()
    assert not list(host.state.glob("profile-*"))


@NEEDS_BASH
def test_recreate_keeps_the_only_copy_when_it_cannot_be_put_back(host: Host) -> None:
    host.exists()
    (host.fake / "load.fails").touch()
    done = host.run("recreate")
    [kept] = host.state.glob("profile-*")
    assert done.returncode != 0 and str(kept) in done.stderr
    assert kept.stat().st_mode & 0o077 == 0
    (host.fake / "load.fails").unlink()
    assert host.run("load", str(kept)).returncode == 0
    assert host.cookies.read_text() == "session"


@NEEDS_BASH
def test_recreate_removes_nothing_when_the_profile_could_not_be_saved(host: Host) -> None:
    host.exists()
    (host.fake / "save.fails").touch()
    assert host.run("recreate").returncode != 0
    assert "rm --force" not in host.calls()
