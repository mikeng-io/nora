"""An agent's part of the shared PostgreSQL: four databases that open for its own logins alone.

Every statement runs inside the server's container as its superuser. A password never leaves this
program in clear: the server is given what it checks one with."""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets

from .docker import StepError, docker, server
from .record import Agent, Installation, RefusedError

#: The most connections an agent's logins may hold together. Its processes use about 75
#: (docs/adr/0053-an-agent-is-an-instance-with-a-database-of-its-own.md), and past these limits a
#: new agent fails by itself and never takes the first one's.
NORA_CONNECTIONS = 90
ORY_CONNECTIONS = 10
PER_AGENT = NORA_CONNECTIONS + 3 * ORY_CONNECTIONS
#: `keto` only on an earlier release; its databases and logins stay after that.
ORY = ("kratos", "keto", "hydra")
#: Every process that has a login of its own (nora/infra/sql/process_logins.py, `PROCESSES`).
PROCESSES = ("main", "door", "presence", "analytics", "signal_bridge", "discord_bridge",
             "whatsapp_bridge", "instagram_bridge", "telegram_bridge")
#: What the migrations give rights to. The groups belong to the server and not to one database.
GROUPS = ("nora_credential_door", "nora_credential_opener", "nora_process")
#: What the bridges' access list may read of its agent (docker-compose.yml, `ory-provision`), of
#: which `managed_authority_block` is there only on an earlier release.
_READABLE = ("managed_person", "managed_alias", "managed_identity_hold", "managed_account",
             "managed_identifier", "managed_authority_block", "access_statement")


#: What the server keeps with each database and each login of an added agent, before its name.
MARK = "nora instance "


def quoted(name: str) -> str:
    """A name as SQL takes it, whoever made it."""
    if not name or "\0" in name:
        raise ValueError("not a name")
    return '"' + name.replace('"', '""') + '"'


def checked_with(password: str) -> str:
    """What PostgreSQL keeps to check `password` with (SCRAM-SHA-256, RFC 5803)."""
    salt, rounds = os.urandom(16), 4096
    salted = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, rounds)

    def keyed(words: bytes) -> bytes:
        return hmac.digest(salted, words, "sha256")

    stored, server_key = hashlib.sha256(keyed(b"Client Key")).digest(), keyed(b"Server Key")
    return "SCRAM-SHA-256${}:{}${}:{}".format(
        rounds, *(base64.b64encode(part).decode() for part in (salt, stored, server_key)))


#: Where the first agent's logins are at home. Every other login without a mark is the operator's.
_FIRST = {**dict.fromkeys(("nora_owner", "nora_access_reader",
                           *(f"nora_{process}" for process in PROCESSES)), "nora"),
          **{part: part for part in ORY}}


def homes_of(database: str) -> dict[str, str]:
    """Every login of an added agent, by the name of its database, with the one it opens."""
    return {**{f"{database}_{end}": database for end in ("owner", "access", *PROCESSES)},
            **{f"{database}_{part}": f"{database}_{part}" for part in ORY}}


class Homes:
    """Which login is at home in which database: by the agents' records, and for what has none by
    the mark the server keeps with each login and each database of an added agent."""

    def __init__(self, server: Postgres) -> None:
        added = {name: at for agent in server.home.agents()
                 for name, at in homes_of(agent.database).items()}
        self._home = {**_FIRST, **added}
        marked = [row.split("|", 1) for row in server.run(f"""
            SELECT 'database', datname FROM pg_database
             WHERE shobj_description(oid, 'pg_database') LIKE '{MARK}%'
            UNION ALL SELECT 'login', rolname FROM pg_roles
             WHERE shobj_description(oid, 'pg_authid') LIKE '{MARK}%'
        """).splitlines()]
        self._added = {*added.values(), *(name for kind, name in marked if kind == "database")}
        # One left by an agent without a record is at home nowhere.
        self._left = {name for kind, name in marked if kind == "login"} - set(self._home)
        self.databases = server.run(
            "SELECT datname FROM pg_database WHERE datname <> 'template0'").splitlines()
        self.open = [tuple(row.split("|", 1)) for row in server.run("""
            SELECT rolname || '|' || datname FROM pg_roles, pg_database
             WHERE rolcanlogin AND NOT rolsuper AND datallowconn
               AND has_database_privilege(pg_roles.oid, pg_database.oid, 'CONNECT')
        """).splitlines()]

    def of_added(self, database: str) -> bool:
        return database in self._added

    def may(self, login: str, database: str) -> bool:
        if login in self._home:
            return self._home[login] == database
        return login not in self._left and database not in self._added


class Postgres:
    """The installation's one server."""

    def __init__(self, home: Installation) -> None:
        found = server(home.project, "db")
        if found is None:
            raise RefusedError("PostgreSQL of this installation does not run")
        self.home, self.container, self._log = home, found, home.control / "failed"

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
        """Take the right to connect from everybody, and from each login of an agent wherever it
        is not at home. A login that is no agent's keeps what it had, but on an added agent's
        databases nobody else ever gets or keeps it."""
        homes = Homes(self)
        kept = [(login, database) for login, database in homes.open
                if homes.may(login, database) and not homes.of_added(database)]
        given = [tuple(row.split("|")) for row in self.run("""
            SELECT DISTINCT rolname || '|' || datname FROM pg_database, aclexplode(datacl) given
              JOIN pg_roles r ON r.oid = given.grantee
             WHERE privilege_type = 'CONNECT' AND NOT r.rolsuper AND datdba <> r.oid
        """).splitlines()]
        self.run("BEGIN;" + "".join(
            f"GRANT CONNECT ON DATABASE {quoted(database)} TO {quoted(login)};"
            for login, database in kept) + "".join(
            f"REVOKE CONNECT ON DATABASE {quoted(database)} FROM {quoted(role)};"
            for role, database in given if not homes.may(role, database)) + "".join(
            f"REVOKE CONNECT ON DATABASE {quoted(database)} FROM PUBLIC;"
            for database in homes.databases) + "COMMIT;", step="close the databases")
        self.refuse_guests()

    def refuse_guests(self) -> None:
        """Ask the server of every login and every database who gets in where it is not at home."""
        homes = Homes(self)
        if guests := [f"{login} opens the database {database}" for login, database in homes.open
                      if not homes.may(login, database)]:
            raise StepError(f"PostgreSQL is not closed off: {'; '.join(guests)}")

    def room(self) -> int:
        """How many connections the server allows beyond what its agents may hold."""
        allowed = int(self.run("SELECT current_setting('max_connections')"))
        return allowed - (len(self.home.agents()) + 1) * PER_AGENT

    def make(self, agent: Agent, passwords: dict[str, str]) -> None:
        """Make the agent's owner, its Ory logins and their databases, each only where it is not
        there. One that is there and is not this agent's stops it before anything is made."""
        ory = [name for part in ORY if (name := f"{agent.database}_{part}") in passwords]
        roles = [owner(agent), reader(agent), *ory]
        self._refuse_strangers(agent)
        agent.will_make(*(f"database {name}" for name in (agent.database, *ory)),
                        *(f"login {role}" for role in roles))
        self.run("".join(f"""
            SELECT 'CREATE ROLE {group} NOLOGIN' WHERE to_regrole('{group}') IS NULL \\gexec
        """ for group in GROUPS), step="make the groups")
        # The owner migrates and nothing else, and a later migration may need a group of its own.
        # A login has its mark from the moment it is there.
        self.run("BEGIN;" + "".join(f"""
            SELECT 'CREATE ROLE {quoted(role)}' WHERE to_regrole('{quoted(role)}') IS NULL \\gexec
            ALTER ROLE {quoted(role)} LOGIN NOSUPERUSER NOCREATEDB NOREPLICATION NOBYPASSRLS
                {'CREATEROLE' if role == owner(agent) else 'NOCREATEROLE'}
                PASSWORD '{checked_with(passwords[role])}';
            COMMENT ON ROLE {quoted(role)} IS '{MARK}{agent.name}';
        """ for role in roles) + f"""
            GRANT SET ON PARAMETER deadlock_timeout TO {quoted(owner(agent))}; COMMIT;
        """, step="make the logins")
        for name in (agent.database, *ory):
            self._make_database(agent, name)
        self.close_all()  # one that was there may have let in others
        self.run("CREATE EXTENSION IF NOT EXISTS vector; CREATE EXTENSION IF NOT EXISTS pg_trgm;",
                 database=agent.database, step="prepare the database")

    def _make_database(self, agent: Agent, name: str) -> None:
        """Nobody can connect to a new one before all that closes it stands, at once."""
        ory = name != agent.database
        opens = [name] if ory else [owner(agent), reader(agent)]
        self.run(f"""
            SELECT 'CREATE DATABASE {quoted(name)} ALLOW_CONNECTIONS false' WHERE NOT EXISTS
                (SELECT 1 FROM pg_database WHERE datname = '{name}') \\gexec
        """, step="make a database")
        self.run(f"""
            BEGIN;
            REVOKE CONNECT, TEMPORARY ON DATABASE {quoted(name)} FROM PUBLIC;
            ALTER DATABASE {quoted(name)} OWNER TO {quoted(opens[0])};
            GRANT CONNECT ON DATABASE {quoted(name)} TO {', '.join(map(quoted, opens))};
            ALTER DATABASE {quoted(name)} CONNECTION LIMIT {
                ORY_CONNECTIONS if ory else NORA_CONNECTIONS};
            COMMENT ON DATABASE {quoted(name)} IS '{MARK}{agent.name}';
            ALTER DATABASE {quoted(name)} ALLOW_CONNECTIONS true;
            COMMIT;
        """, step="close a database")

    def _refuse_strangers(self, agent: Agent) -> None:
        homes = homes_of(agent.database)
        listed = ", ".join(f"'{name}'" for name in {*homes, *homes.values()})
        strangers = self.run(f"""
            SELECT 'database ' || datname FROM pg_database WHERE datname IN ({listed})
            UNION ALL SELECT 'login ' || rolname FROM pg_roles WHERE rolname IN ({listed})
        """).splitlines()
        if strangers := [one for one in strangers if one not in agent.made]:
            raise RefusedError(f"PostgreSQL has something by these names that is not this agent's: "
                               f"{', '.join(strangers)}")

    def will_make_logins(self, agent: Agent) -> None:
        """Note the logins of the agent's processes, which the release's own command makes."""
        agent.will_make(*(f"login {agent.database}_{process}" for process in PROCESSES))

    def let_the_reader_read(self, agent: Agent) -> None:
        """What the bridges' access list reads, once the migrations have made it."""
        self.run(f"""
            SELECT format('GRANT SELECT ON public.%I TO %I', name, '{reader(agent)}')
              FROM unnest(ARRAY[{', '.join(f"'{table}'" for table in _READABLE)}]) AS readable(name)
             WHERE to_regclass('public.' || name) IS NOT NULL \\gexec
        """, database=agent.database, step="let the list read")

    def mark_logins(self, agent: Agent) -> None:
        """Mark what the release's command made. It was told this agent's database, so a login of
        such a name that has a right on it is this agent's."""
        logins = ", ".join(f"'{agent.database}_{process}'" for process in PROCESSES)
        self.run(f"""
            SELECT format('COMMENT ON ROLE %I IS %L', rolname, '{MARK}{agent.name}')
              FROM pg_roles JOIN pg_database ON datname = '{agent.database}'
             WHERE rolname IN ({logins}) AND shobj_description(pg_roles.oid, 'pg_authid') IS NULL
               AND shobj_description(pg_database.oid, 'pg_database') = '{MARK}{agent.name}'
               AND has_database_privilege(pg_roles.oid, pg_database.oid, 'CONNECT') \\gexec
        """, step="mark the logins")

    def lets_in(self, login: str, database: str) -> bool:
        """Whether the server has the login and its right to connect, by its own books."""
        return self.run(f"SELECT has_database_privilege(oid, '{database}', 'CONNECT') "
                        f"FROM pg_roles WHERE rolname = '{login}'").strip() == "t"

    def _tried(self, login: str, password: str, database: str) -> str:
        """The server's answer to a login."""
        # It asks nobody on 127.0.0.1 for a password, so this goes by the container's own address.
        return docker(
            "exec", "-e", "PGPASSWORD", self.container, "sh", "-c",
            'psql -X -q -A -t -h "$(hostname -i | cut -d" " -f1)" -U "$1" -d "$2" -c "SELECT 1" '
            "2>&1 || true", "psql", login, database, env={"PGPASSWORD": password},
            step="try a login").strip()

    def opens(self, login: str, password: str, database: str) -> bool:
        """Whether a login gets into a database. Anything but a plain refusal is no answer."""
        return self._let_in(self._tried(login, password, database))

    def _let_in(self, answer: str) -> bool:
        if answer == "1":
            return True
        if "permission denied for database" in answer:
            return False
        raise StepError("trying a login: the server gave neither way in nor a refusal")

    def takes(self, login: str, password: str, database: str) -> bool:
        """The same of a login that may be gone, or have another password by now."""
        answer = self._tried(login, password, database)
        return "password authentication failed" not in answer and self._let_in(answer)

    def sizes(self, agent: Agent) -> dict[str, str]:
        rows = self.run("SELECT datname || '|' || pg_size_pretty(pg_database_size(oid)) "
                        "FROM pg_database WHERE shobj_description(oid, 'pg_database') = "
                        f"'{MARK}{agent.name}' ORDER BY datname").splitlines()
        return dict(row.split("|", 1) for row in rows)

    def drop(self, agent: Agent) -> None:
        """Take away what the record names, and of that only what carries the agent's name."""
        marked = f"= '{MARK}{agent.name}'"
        self.mark_logins(agent)  # while its database is there to say whose they are
        for kind, name in [one.split(" ", 1) for one in agent.made]:
            if kind == "database":
                self.run(f"""
                    SELECT 'DROP DATABASE {quoted(name)} WITH (FORCE)' FROM pg_database
                     WHERE datname = '{name}' AND (shobj_description(oid, 'pg_database') {marked}
                        -- One that was made and never opened: a stop came between the two.
                        OR shobj_description(oid, 'pg_database') IS NULL AND NOT datallowconn)
                    \\gexec
                """, step="delete a database")
        for kind, name in [one.split(" ", 1) for one in agent.made]:
            if kind == "login":  # `DROP OWNED` takes the rights it was given on the server itself
                self.run(f"""
                    SELECT s FROM pg_roles, unnest(ARRAY['DROP OWNED BY {quoted(name)}',
                                                         'DROP ROLE {quoted(name)}']) s
                     WHERE rolname = '{name}' AND NOT rolsuper
                       AND shobj_description(oid, 'pg_authid') {marked} \\gexec
                """, step="delete a login")


def owner(agent: Agent) -> str:
    return f"{agent.database}_owner"


def reader(agent: Agent) -> str:
    return f"{agent.database}_access"


def new_password() -> str:
    return secrets.token_urlsafe(32)
