"""An agent's part of the shared PostgreSQL: four databases that open for its own logins alone.

Every statement runs inside the server's container as its superuser. A password never leaves this
program in clear: the server is given what it checks one with."""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import secrets

from .docker import StepError, docker, server
from .record import Agent, Installation, RefusedError

#: The most connections an agent's logins may hold together. Its processes use about 75
#: (docs/adr/0053-an-agent-is-an-instance-with-a-database-of-its-own.md), and past these limits a
#: new agent fails by itself and never takes the first one's.
NORA_CONNECTIONS = 90
ORY_CONNECTIONS = 10
PER_AGENT = NORA_CONNECTIONS + 3 * ORY_CONNECTIONS
ORY = ("kratos", "keto", "hydra")
#: Every process that has a login of its own (nora/infra/sql/process_logins.py, `PROCESSES`).
PROCESSES = ("main", "door", "presence", "analytics", "signal_bridge", "discord_bridge",
             "whatsapp_bridge", "instagram_bridge", "telegram_bridge")
#: What the migrations give rights to. The groups belong to the server and not to one database.
_GROUPS = ("nora_credential_door", "nora_credential_opener", "nora_process")
#: What the bridges' access list may read of its agent (docker-compose.yml, `ory-provision`).
_READABLE = ("managed_person", "managed_alias", "managed_identity_hold", "managed_account",
             "managed_identifier", "managed_authority_block")


def quoted(name: str) -> str:
    if not re.fullmatch(r"[a-z][a-z0-9_-]*", name):
        raise ValueError("not a name made here")
    return f'"{name}"'


def checked_with(password: str) -> str:
    """What PostgreSQL keeps to check `password` with (SCRAM-SHA-256, RFC 5803)."""
    salt, rounds = os.urandom(16), 4096
    salted = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, rounds)

    def keyed(words: bytes) -> bytes:
        return hmac.digest(salted, words, "sha256")

    stored, server_key = hashlib.sha256(keyed(b"Client Key")).digest(), keyed(b"Server Key")
    return "SCRAM-SHA-256${}:{}${}:{}".format(
        rounds, *(base64.b64encode(part).decode() for part in (salt, stored, server_key)))


class Postgres:
    """The installation's one server."""

    def __init__(self, home: Installation) -> None:
        found = server(home.project, "db")
        if found is None:
            raise RefusedError("PostgreSQL of this installation does not run")
        self.container, self._log = found, home.control / "failed"

    def run(self, sql: str, *, database: str = "postgres", step: str = "ask PostgreSQL") -> str:
        """Run statements in one connection, stop at the first that fails, and answer the rows."""
        return docker(
            "exec", "-i", self.container, "sh", "-c",
            'exec psql -X -q -A -t -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$1"', "psql",
            database, given=sql, step=step, log=self._log)

    @property
    def superuser(self) -> str:
        return self.run("SELECT current_user").strip()

    def address(self, database: str) -> str:
        """The superuser's own address, for a single step that nobody else may do."""
        password = docker("exec", self.container, "printenv", "POSTGRES_PASSWORD",
                          step="read the server's password").rstrip("\n")
        return f"postgresql+asyncpg://{self.superuser}:{password}@db:5432/{database}"

    def close_all(self) -> None:
        """Take the right to connect from everybody, on every database of the server, and leave it
        to each login that had it. A login made later has it nowhere but where it is given."""
        self.run("""
            SELECT format('GRANT CONNECT ON DATABASE %I TO %I', datname, rolname)
              FROM pg_database CROSS JOIN pg_roles
             WHERE datallowconn AND rolcanlogin AND NOT rolsuper
               AND rolname NOT LIKE 'pg\\_%'
               -- An added agent's was given its own databases and is never given one more here.
               AND NOT EXISTS (SELECT 1 FROM pg_database added
                                WHERE shobj_description(added.oid, 'pg_database')
                                      LIKE 'nora instance %'
                                  AND starts_with(rolname || '_', added.datname || '_'))
               AND has_database_privilege(pg_roles.oid, pg_database.oid, 'CONNECT') \\gexec
            SELECT format('REVOKE CONNECT ON DATABASE %I FROM PUBLIC', datname)
              FROM pg_database WHERE datname <> 'template0' \\gexec
        """, step="close the databases")

    def room(self) -> int:
        """How many connections the server allows beyond what its agents may hold."""
        allowed, agents = self.run(
            "SELECT current_setting('max_connections')::int; SELECT count(*) FROM pg_database "
            "WHERE shobj_description(oid, 'pg_database') LIKE 'nora instance %'").split()
        return int(allowed) - (int(agents) // (1 + len(ORY)) + 1) * PER_AGENT

    def make(self, agent: Agent, passwords: dict[str, str]) -> None:
        """Make the agent's owner, its Ory logins and their databases, each only where it is not
        there. One that is there and is not this agent's stops it before anything is made."""
        names = [agent.database, *(f"{agent.database}_{part}" for part in ORY)]
        roles = [owner(agent), reader(agent), *names[1:]]
        self._refuse_strangers(agent)
        agent.will_make(*(f"database {name}" for name in names), *(f"login {r}" for r in roles))
        groups = "".join(f"""
            SELECT 'CREATE ROLE {group} NOLOGIN' WHERE to_regrole('{group}') IS NULL \\gexec
        """ for group in _GROUPS)
        # The owner migrates and nothing else, and a later migration may need a group of its own.
        logins = "".join(f"""
            SELECT 'CREATE ROLE {quoted(role)}' WHERE to_regrole('{quoted(role)}') IS NULL \\gexec
            ALTER ROLE {quoted(role)} LOGIN NOSUPERUSER NOCREATEDB NOREPLICATION NOBYPASSRLS
                {'CREATEROLE' if role == owner(agent) else 'NOCREATEROLE'}
                PASSWORD '{checked_with(passwords[role])}';
            COMMENT ON ROLE {quoted(role)} IS 'nora instance {agent.name}';
        """ for role in roles)
        databases = "".join(f"""
            SELECT 'CREATE DATABASE {quoted(name)}' WHERE NOT EXISTS
                (SELECT 1 FROM pg_database WHERE datname = '{name}') \\gexec
            REVOKE CONNECT, TEMPORARY ON DATABASE {quoted(name)} FROM PUBLIC;
            ALTER DATABASE {quoted(name)} OWNER TO {quoted(role)};
            GRANT CONNECT ON DATABASE {quoted(name)} TO {quoted(role)};
            ALTER DATABASE {quoted(name)} CONNECTION LIMIT {limit};
            COMMENT ON DATABASE {quoted(name)} IS 'nora instance {agent.name}';
        """ for name, role, limit in [
            (names[0], owner(agent), NORA_CONNECTIONS),
            *((name, name, ORY_CONNECTIONS) for name in names[1:])])
        self.run(groups + logins + databases, step="make the databases")
        self.run(f"""
            CREATE EXTENSION IF NOT EXISTS vector; CREATE EXTENSION IF NOT EXISTS pg_trgm;
            GRANT CONNECT ON DATABASE {quoted(names[0])} TO {quoted(reader(agent))};
        """, database=names[0], step="prepare the database")

    def _refuse_strangers(self, agent: Agent) -> None:
        strangers = self.run(f"""
            SELECT 'database ' || datname FROM pg_database
             WHERE starts_with(datname || '_', '{agent.database}_')
            UNION ALL SELECT 'login ' || rolname FROM pg_roles
             WHERE starts_with(rolname || '_', '{agent.database}_')
        """).splitlines()
        if strangers := [one for one in strangers if one not in agent.made]:
            raise RefusedError(f"PostgreSQL has something by these names that is not this agent's: "
                               f"{', '.join(strangers)}")

    def will_make_logins(self, agent: Agent) -> None:
        """Note the logins of the agent's processes, which the release's own command makes."""
        agent.will_make(*(f"login {agent.database}_{process}" for process in PROCESSES))

    def let_the_reader_read(self, agent: Agent) -> None:
        """What the bridges' access list reads, once the migrations have made it."""
        self.run("".join(f"GRANT SELECT ON public.{table} TO {quoted(reader(agent))};"
                         for table in _READABLE), database=agent.database, step="let the list read")

    def lets_in(self, login: str, database: str) -> bool:
        """Whether the server has the login and its right to connect, by its own books."""
        return self.run(f"SELECT has_database_privilege(oid, '{database}', 'CONNECT') "
                        f"FROM pg_roles WHERE rolname = '{login}'").strip() == "t"

    def opens(self, login: str, password: str, database: str) -> bool:
        """Whether a login gets into a database. Anything but a plain refusal is no answer."""
        answer = docker(
            "exec", "-e", "PGPASSWORD", self.container, "sh", "-c",
            'psql -X -q -A -t -h 127.0.0.1 -U "$1" -d "$2" -c "SELECT 1" 2>&1 || true', "psql",
            login, database, env={"PGPASSWORD": password}, step="try a login").strip()
        if answer == "1":
            return True
        if "permission denied for database" in answer:
            return False
        raise StepError("trying a login: the server gave neither way in nor a refusal")

    def sizes(self, agent: Agent) -> dict[str, str]:
        rows = self.run("SELECT datname || '|' || pg_size_pretty(pg_database_size(oid)) "
                        "FROM pg_database WHERE shobj_description(oid, 'pg_database') = "
                        f"'nora instance {agent.name}' ORDER BY datname").splitlines()
        return dict(row.split("|", 1) for row in rows)

    def drop(self, agent: Agent) -> None:
        """Take away what the record names, and of that only what carries the agent's name."""
        marked = f"= 'nora instance {agent.name}'"
        for kind, name in [one.split(" ", 1) for one in agent.made]:
            if kind == "database":
                self.run(f"""
                    SELECT 'DROP DATABASE {quoted(name)} WITH (FORCE)' FROM pg_database
                     WHERE datname = '{name}' AND shobj_description(oid, 'pg_database') {marked}
                    \\gexec
                """, step="delete a database")
        logins = [name for kind, name in (one.split(" ", 1) for one in agent.made)
                  if kind == "login"]
        for name in logins:  # `DROP OWNED` takes the rights a login was given on the server itself
            self.run(f"""
                SELECT s FROM pg_roles, unnest(ARRAY['DROP OWNED BY {quoted(name)}',
                                                     'DROP ROLE {quoted(name)}']) s
                 WHERE rolname = '{name}' AND NOT rolsuper \\gexec
            """, step="delete a login")


def owner(agent: Agent) -> str:
    return f"{agent.database}_owner"


def reader(agent: Agent) -> str:
    return f"{agent.database}_access"


def new_password() -> str:
    return secrets.token_urlsafe(32)
