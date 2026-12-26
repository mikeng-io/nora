"""`nora-accounts`, the sandbox service on the host, run for real against a stand-in for `sbx`."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tarfile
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
  "rm --force") rm -f exists rules ;;
  "exec -e") echo "$ACCOUNTS_RECOGNISER" > given; sleep 1 ;;
  "exec -i") [ -f load.fails ] && exit 1; cat > loaded ;;
  "exec nora-accounts") cat profile.tgz ;;
esac
"""


class Host:
    def __init__(self, directory: Path) -> None:
        self.fake, self.bin = directory / "fake", directory / "bin"
        self.state = directory / "state"
        for folder in (self.fake, self.bin):
            folder.mkdir()
        self.program("sbx", SBX)
        self.program("curl", '#!/bin/sh\necho \'{"service": "accountsd", "live": true}\'\n')
        self.program("systemctl", '#!/bin/sh\n[ -f "$FAKE/unit.runs" ]\n')
        # macOS has no `timeout`; the script's own limits are not what is tested.
        self.program("timeout", '#!/bin/sh\nshift\nexec "$@"\n')
        (directory / "secret.toml").write_text(
            f'[credentials]\nACCOUNTS_SANDBOX_RECOGNISER = "{KNOWN}"\n')
        (directory / "profile/Default").mkdir(parents=True)
        (directory / "profile/Default/Cookies").write_text("session")
        with tarfile.open(self.fake / "profile.tgz", "w:gz") as archive:
            archive.add(directory / "profile", "profile")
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
@pytest.mark.parametrize("words", [("save", "file"), ("load", "file"), ("recreate",)])
def test_the_profile_is_left_alone_while_the_browser_runs(
    host: Host, tmp_path: Path, words: tuple[str, ...],
) -> None:
    host.exists()
    (host.fake / "unit.runs").touch()
    (tmp_path / "file").touch() if words[0] == "load" else None
    done = host.run(words[0], *(str(tmp_path / word) for word in words[1:]))
    assert done.returncode == 4
    assert "exec" not in host.calls() and "rm" not in host.calls()


@NEEDS_BASH
def test_recreate_carries_the_sessions_over_and_leaves_no_copy(host: Host) -> None:
    host.exists()
    assert host.run("recreate").returncode == 0
    assert (host.fake / "loaded").read_bytes() == (host.fake / "profile.tgz").read_bytes()
    assert not list(host.state.glob("profile-*"))


@NEEDS_BASH
def test_recreate_keeps_the_only_copy_when_it_cannot_be_put_back(host: Host) -> None:
    host.exists()
    (host.fake / "load.fails").touch()
    assert host.run("recreate").returncode != 0
    [kept] = host.state.glob("profile-*")
    assert kept.read_bytes() == (host.fake / "profile.tgz").read_bytes()
    assert kept.stat().st_mode & 0o077 == 0


@NEEDS_BASH
def test_recreate_removes_nothing_when_the_profile_could_not_be_saved(host: Host) -> None:
    host.exists()
    (host.fake / "profile.tgz").write_text(json.dumps("no archive"))
    assert host.run("recreate").returncode != 0
    assert "rm --force" not in host.calls()
