"""An agent's part of the shared Redis: users that reach keys of its own prefix and no other.

Redis reads its users from one file, which its start writes from the first agent's part and the
files of this folder. A user of the server's own, whose password nobody outside is told, reads
them again without a restart."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

from .docker import StepError, docker, server
from .record import FOLDER, Agent, Installation, RefusedError, write_private

ROLES = ("producer", "consumer", "inspector")
#: Where the release's own start has written the first agent's users and not yet begun to serve.
_BEFORE = "chown redis:redis /run/acl/users.acl &&"
_USER = re.compile(r'"user (nq-(?:producer|consumer|inspector)) on >\$\$\w+ ~nq:\* ([^"]+)"')
_INSIDE = "/agents"
#: The keeper reaches the added agents' keys, to count and delete them, and never the first one's.
_GATHER = """\
# Written by `nora instance`. It puts the users of every agent into Redis's one file.
set -eu
umask 077
cd /run/acl
[ "$1" != start ] || cp users.acl first
[ -s keeper ] || head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \\n' > keeper
{ cat first
  echo "user nq-keeper on >$(cat keeper) ~nq-* +acl|load +ping +scan +unlink +memory|usage"
  cat /agents/*.acl 2>/dev/null || :; } > next
chown redis:redis next
mv next users.acl
export REDISCLI_AUTH="$(cat keeper)"
[ "$1" = start ] || redis-cli --user nq-keeper --no-auth-warning ACL LOAD
"""


def users_folder(home: Installation) -> Path:
    return home.root / FOLDER / ".redis"


def shared_part(home: Installation, redis: dict[str, Any]) -> dict[str, Any]:
    """What the server's service is given on top of the release's, so that agents can be added."""
    command = redis["entrypoint"][-1]
    if command.count(_BEFORE) != 1:
        raise RefusedError("this release starts Redis in a way that no agent can be added to")
    return {"services": {"redis": {
        "entrypoint": [*redis["entrypoint"][:-1],
                       command.replace(_BEFORE, f"sh {_INSIDE}/gather start && {_BEFORE}")],
        "volumes": [f"{users_folder(home)}:{_INSIDE}:ro"]}}}


def write_gather(home: Installation) -> None:
    users_folder(home).mkdir(mode=0o700, parents=True, exist_ok=True)
    (users_folder(home) / "gather").write_text(_GATHER)


class Queue:
    def __init__(self, home: Installation) -> None:
        found = server(home.project, "redis")
        if found is None:
            raise RefusedError("Redis of this installation does not run")
        self.container, self._home = found, home

    def shared(self) -> bool:
        """Whether the server that runs can be given another agent's users."""
        return docker("exec", self.container, "sh", "-c",
                      "[ -s /run/acl/keeper ] && echo yes || echo no",
                      step="ask Redis").strip() == "yes"

    def allow(self, agent: Agent, passwords: dict[str, str], entrypoint: str) -> None:
        """Give the agent its users, with the same commands as the first one's of this release."""
        commands = dict(_USER.findall(entrypoint))
        if len(commands) != len(ROLES):
            raise RefusedError("this release's users of Redis cannot be read")
        lines = "".join(
            f"user {agent.queue}-{role} on #{hashlib.sha256(passwords[role].encode()).hexdigest()} "
            f"~{agent.queue}:* {commands[f'nq-{role}']}\n" for role in ROLES)
        path = users_folder(self._home) / f"{agent.name}.acl"
        if path.exists() and path.read_text() == lines and self.opens(
                f"{agent.queue}-inspector", passwords["inspector"], f"{agent.queue}:probe"):
            return
        agent.will_make(f"queue {agent.queue}")
        write_private(path, lines)
        self._load()

    def _load(self) -> None:
        said = docker("exec", self.container, "sh", f"{_INSIDE}/gather", "again",
                      step="give Redis its users")
        if said.strip() != "OK":
            raise StepError("Redis did not take its users")

    def opens(self, user: str, password: str, key: str) -> bool:
        """Whether a user may read a key; anything but an answer or a refusal is neither."""
        said = docker("exec", "-e", "REDISCLI_AUTH", self.container, "redis-cli", "--user", user,
                      "--no-auth-warning", "GET", key, env={"REDISCLI_AUTH": password},
                      step="try a user of Redis").strip()
        if said.startswith(("NOPERM", "NOAUTH", "AUTH failed", "WRONGPASS")):
            return False
        if said and not said.startswith("(nil)"):
            raise StepError("trying a user of Redis: the server gave neither a value nor a refusal")
        return True

    def _keeper(self, script: str) -> str:
        return docker("exec", self.container, "sh", "-c",
                      'export REDISCLI_AUTH=$(cat /run/acl/keeper); '
                      'cli() { redis-cli --user nq-keeper --no-auth-warning "$@"; }; ' + script,
                      step="ask Redis for an agent's keys")

    def count(self, agent: Agent) -> int:
        return int(self._keeper(f"cli --scan --pattern '{agent.queue}:*' | wc -l"))

    def forget(self, agent: Agent) -> None:
        """Take its users away first, so that nothing is written while its keys are deleted."""
        if f"queue {agent.queue}" not in agent.made:
            return
        (users_folder(self._home) / f"{agent.name}.acl").unlink(missing_ok=True)
        self._load()
        self._keeper(f"cli --scan --pattern '{agent.queue}:*' | "
                     "while read -r key; do cli UNLINK \"$key\" >/dev/null; done")
