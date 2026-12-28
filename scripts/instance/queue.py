"""An agent's part of the shared Redis: users that reach keys of its own prefix and no other.

Redis reads its users from one file. Its start writes the first agent's into it, and adds those
that lie in its volume where `.env` says so (docker-compose.yml, `NORA_ADDED_AGENTS`). A user of the
server's own, whose password nobody outside is told, reads them again without a restart."""

from __future__ import annotations

import hashlib
import re
import secrets

from .docker import StepError, docker, server
from .record import Agent, Installation, RefusedError

ROLES = ("producer", "consumer", "inspector")
#: The line of `.env` with which Redis' start reads the added agents' users.
SWITCH = "NORA_ADDED_AGENTS"
_USER = re.compile(r'"user (nq-(?:producer|consumer|inspector)) on >\$\$\w+ ~nq:\* ([^"]+)"')
#: It reaches the added agents' keys, to count and delete them, and never the first one's.
_KEEPER = """\
umask 077; mkdir -p /data/agents; cd /data/agents
[ -s keeper.acl ] && exit
head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n' > keeper
echo "user nq-keeper on >$(cat keeper) ~nq-* +acl|load +ping +scan +unlink +memory|usage" > new
mv new keeper.acl
"""
#: Put a file of users in place, or take it away where none is given, and have the server read all
#: again. One that it refuses would keep it from starting, so that one goes at once.
_LOAD = """\
set -eu; umask 077; cd /data/agents
[ "$2" = none ] && rm -f "$1.acl" || { cat > new; mv new "$1.acl"; }
gather() {
  { grep -E '^user (default|nq-(producer|consumer|inspector)) ' /run/acl/users.acl
    cat /data/agents/*.acl; } > /run/acl/next
  chown redis:redis /run/acl/next; mv /run/acl/next /run/acl/users.acl
  REDISCLI_AUTH=$(cat keeper) redis-cli --user nq-keeper --no-auth-warning ACL LOAD; }
said=$(gather); echo "$said"; [ "$said" = OK ] || { rm -f "$1.acl"; gather > /dev/null; }
"""


#: Whoever erases a unit may read and delete what waits, of every agent and nothing else. No name of
#: an agent begins with `_`.
_ERASER, ERASER_MAY = "_eraser", "~nq:in:* ~nq-*:in:* +xrange +xdel +ping"


class Queue:
    def __init__(self, home: Installation) -> None:
        found = server(home.project, "redis")
        if found is None:
            raise RefusedError("Redis of this installation does not run")
        self.container = found

    def shared(self) -> bool:
        """Whether the server that runs has read the others' users."""
        return self._keeper("cli PING 2>&1 || true").strip() == "PONG"

    def make_keeper(self) -> None:
        docker("exec", self.container, "sh", "-c", _KEEPER, step="make Redis' keeper")

    def allow(self, agent: Agent, passwords: dict[str, str], entrypoint: str) -> None:
        """Give the agent its users, with the same commands as the first one's of this release."""
        commands = dict(_USER.findall(entrypoint))
        if len(commands) != len(ROLES):
            raise RefusedError("this release's users of Redis cannot be read")
        lines = "".join(
            f"user {agent.queue}-{role} on #{hashlib.sha256(passwords[role].encode()).hexdigest()} "
            f"~{agent.queue}:* {commands[f'nq-{role}']}\n" for role in ROLES)
        there = docker("exec", self.container, "sh", "-c",
                       f"cat /data/agents/{agent.name}.acl 2>/dev/null || true",
                       step="read an agent's users")
        if there == lines and self.opens(
                f"{agent.queue}-inspector", passwords["inspector"], f"{agent.queue}:probe"):
            return
        agent.will_make(f"queue {agent.queue}")
        self._load(agent.name, lines)

    def let_erase(self) -> str:
        """Make the login that may delete arrivals, or give it another password, and tell that."""
        password = secrets.token_hex(32)
        self._load(_ERASER, f"user nq-eraser on #{hashlib.sha256(password.encode()).hexdigest()} "
                            f"{ERASER_MAY}\n")
        return password

    def end_erasing(self) -> None:
        self._load(_ERASER, None)

    def _load(self, name: str, lines: str | None) -> None:
        said = docker("exec", "-i", self.container, "sh", "-c", _LOAD, "sh", name,
                      "none" if lines is None else "these", given=lines,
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
                      'export REDISCLI_AUTH=$(cat /data/agents/keeper 2>/dev/null); '
                      'cli() { redis-cli --user nq-keeper --no-auth-warning "$@"; }; ' + script,
                      step="ask Redis for an agent's keys")

    def count(self, agent: Agent) -> int:
        return int(self._keeper(f"cli --scan --pattern '{agent.queue}:*' | wc -l"))

    def forget(self, agent: Agent) -> None:
        """Take its users away first, so that nothing is written while its keys are deleted."""
        if f"queue {agent.queue}" not in agent.made:
            return
        self._load(agent.name, None)
        self._keeper(f"cli --scan --pattern '{agent.queue}:*' | "
                     "while read -r key; do cli UNLINK \"$key\" >/dev/null; done")
