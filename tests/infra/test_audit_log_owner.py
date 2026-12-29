"""The audit log on a host that `nora instance` prepared, and for an agent it added: the tables are
made and owned by a login that is no superuser, and each process writes by a login of its own."""

from __future__ import annotations

import secrets
from collections.abc import Callable, Iterator

import pytest
import sqlalchemy as sa
from alembic import command
from sqlalchemy.exc import IntegrityError, ProgrammingError
from testcontainers.core.container import DockerContainer

from nora.domain.audit_log import AuditKind, happened, new_id
from nora.infra.sql.audit_log import SqlAuditLog
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.item_registration import serve_every_unit
from nora.infra.sql.migrations_runner import alembic_config, run_migrations
from nora.infra.sql.process_logins import PROCESSES, make_process_logins
from scripts.ci_images import image_for_ci
from scripts.instance import prepare
from scripts.instance.postgres import Postgres, checked_with, new_password, owner
from scripts.instance.record import Installation
from tests.conftest import PG_IMAGE
from tests.infra.old_tables import up_to_the_drop
from tests.infra.test_agents_apart import COMPOSE, _agent, _databases, _until
from tests.infra.test_audit_log import NORA, OURS, ROWS, SAYS, Logged, a_pass, use_tool

BEFORE = "0240_who_is_outside_a_room"
TABLES = ("audit_log", "audit_log_count", "audit_log_target", "audit_log_usage",
          "service_instance")
#: Whose each table and function is, and what the processes may do with it.
MADE = sa.text("""
    SELECT relname AS name, pg_get_userbyid(relowner) AS owner FROM pg_class
     WHERE relname = ANY(:tables)
    UNION ALL SELECT proname, pg_get_userbyid(proowner) FROM pg_proc
     WHERE pronamespace = 'public'::regnamespace AND proname LIKE 'audit_log%'""")
RIGHTS = sa.text("""
    SELECT table_name, column_name, privilege_type, grantee
      FROM information_schema.column_privileges
     WHERE table_name = ANY(:tables) AND grantee IN ('nora_process', 'nora_credential_opener')
    UNION ALL SELECT proname, NULL, 'EXECUTE', role FROM pg_proc,
        unnest(ARRAY['nora_process', 'nora_credential_opener']) role
     WHERE proname LIKE 'audit_log%' AND has_function_privilege(role, pg_proc.oid, 'EXECUTE')""")


class Server:
    """An installation's PostgreSQL, with the superuser's address of each database in it."""

    def __init__(self, home: Installation, address: str) -> None:
        self.home, self.postgres, self._address = home, Postgres(home), address

    def at(self, database: str, login: str = "nora", password: str = "of-the-server") -> str:  # noqa: S107
        return f"postgresql+asyncpg://{login}:{password}@{self._address}/{database}"


@pytest.fixture(scope="module")
def server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Server]:
    root = tmp_path_factory.mktemp("host")
    home = Installation(root=root, project=f"owned{secrets.token_hex(4)}", compose=COMPOSE,
                        control=root / "control")
    container = DockerContainer(image_for_ci(PG_IMAGE)).with_kwargs(labels={
        "com.docker.compose.project": home.project, "com.docker.compose.service": "db",
        "com.docker.compose.oneoff": "False",
    }).with_tmpfs_mount("/var/lib/postgresql", "size=1g").with_exposed_ports(5432).with_envs(
        POSTGRES_USER="nora", POSTGRES_DB="nora", POSTGRES_PASSWORD="of-the-server")  # noqa: S106 - a generated server
    with container:
        _until(lambda: Postgres(home).run("SELECT 1", database="nora"))
        yield Server(home, f"{container.get_container_host_ip()}:"
                           f"{container.get_exposed_port(5432)}")


def added(
    server: Server, name: str = "ora", *, migrate: Callable[[str], None] = run_migrations,
) -> tuple[str, str, dict[str, str]]:
    """As `nora instance add` makes one: the owner migrates, and its processes' logins follow."""
    agent = _agent(server.home, name)
    passwords = _databases(server.home, agent)
    migrate(server.at(agent.database, owner(agent), passwords[owner(agent)]))
    return (agent.database, passwords[owner(agent)],
            make_process_logins(server.at(agent.database)))


def prepared(server: Server, *, at: str | None = None) -> tuple[str, str, dict[str, str]]:
    """The first agent as `prepare` leaves it; `at`: before a release brings what came since."""
    database, password = "nora", new_password()
    if at is not None:
        server.postgres.run("DROP DATABASE nora WITH (FORCE)")
        server.postgres.run("CREATE DATABASE nora")
        up_to_the_drop(server.at(database))
    else:
        run_migrations(server.at(database))
    logins = make_process_logins(server.at(database), renew=True)
    if at is not None:
        command.downgrade(alembic_config(server.at(database)), at)
    server.postgres.run(f"""
        SELECT 'CREATE ROLE nora_owner' WHERE to_regrole('nora_owner') IS NULL \\gexec
        ALTER ROLE nora_owner LOGIN NOSUPERUSER NOCREATEDB CREATEROLE NOREPLICATION NOBYPASSRLS
            PASSWORD '{checked_with(password)}';
        GRANT CONNECT, CREATE ON DATABASE nora TO nora_owner;
        GRANT SET ON PARAMETER deadlock_timeout TO nora_owner;
    """)
    prepare._give_schema(server.postgres)
    server.postgres.run("""
        ALTER DEFAULT PRIVILEGES FOR ROLE nora_owner IN SCHEMA public
            GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO nora_process;
    """, database=database)
    return database, password, logins


@pytest.mark.parametrize("host", ["added agent", "prepared after it", "prepared before it"])
async def test_the_log_works_where_its_owner_is_no_superuser(server, clean_pg_url, host):
    if host == "added agent":
        owned_by, (database, _, logins) = "nora_ora_owner", added(server)
    else:
        owned_by, (database, password, logins) = "nora_owner", prepared(
            server, at=BEFORE if host == "prepared before it" else None)
        run_migrations(server.at(database, owned_by, password))
    superuser, usual = create_sql_engine(server.at(database)), create_sql_engine(clean_pg_url)
    engines = {process: serve_every_unit(create_sql_engine(address))
               for process, address in logins.items()}
    everything = Logged(superuser)
    try:
        async with superuser.connect() as conn, usual.connect() as other:
            assert await conn.scalar(sa.text(
                "SELECT rolsuper FROM pg_roles WHERE rolname = :name"), {"name": owned_by}) is False
            made = (await conn.execute(MADE, {"tables": list(TABLES)})).all()
            assert len(made) == 11 and {row.owner for row in made} == {owned_by}
            rights = {tuple(row) for row in await conn.execute(RIGHTS, {"tables": list(TABLES)})}
            assert rights == {
                tuple(row) for row in await other.execute(RIGHTS, {"tables": list(TABLES)})}
        for statement in filter(str.strip, ROWS.split(";")):
            await everything.run(statement)

        # Every process has what it takes to write, and ends its own.
        for process in PROCESSES:
            log = Logged(engines[process])
            happened(AuditKind("garden.watered", SAYS, (6003, 99)), actor="service",
                     counts={("came", process): 1})
            assert len(await log.seen(kinds=["garden.watered"])) == 1 and not log.lost()
            await log.record.close()
            await everything.run("DELETE FROM audit_log")

        main = Logged(engines["main"])
        with a_pass():
            await use_tool()
        whole, [tool] = await main.story()
        assert (whole.status, tool.status, main.lost()) == ("success", "success", False)

        # What a bridge left is closed by the main process, and by no other login.
        bridge = SqlAuditLog(engines["presence"], "presence", "1.0.0")
        await bridge.sign()
        async with engines["presence"].begin() as conn:
            await conn.execute(sa.text(NORA.format(run=bridge.id, ours=OURS)))
        with pytest.raises(ProgrammingError, match="permission denied"):
            await bridge.close_left()
        with pytest.raises(IntegrityError, match="another login"):
            await Logged(engines["door"]).run(
                "UPDATE audit_log SET status = 'success', ended_at = now() + interval '1 hour'")
        await Logged(engines["presence"]).run(
            "UPDATE service_instance SET last_sign_at = now() - interval '1 day' WHERE id = :id",
            id=bridge.id)
        assert await main.record.prune_all() == 0
        assert {one.status_code for one in await main.seen()} == {None, "lost"}

        # A person who goes leaves the entry, which then names nobody.
        person = new_id()
        await everything.run("INSERT INTO managed_person (id, person_id) VALUES (:id, 'ash')",
                             id=person)
        await main.run("INSERT INTO audit_log (kind, actor, person_id, service_instance_id) "
                       "SELECT 'x.y', 'person', :id, id FROM service_instance "
                       "WHERE written_by = SESSION_USER LIMIT 1", id=person)
        await main.run("DELETE FROM managed_person WHERE id = :id", id=person)
        assert [tuple(row) for row in await main.run(
            "SELECT person_id FROM audit_log WHERE actor = 'person'")] == [(None,)]
    finally:
        for engine in (superuser, usual, *engines.values()):
            await engine.dispose()
