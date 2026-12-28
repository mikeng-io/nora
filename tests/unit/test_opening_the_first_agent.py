"""What `nora instance add` does once to the agent that runs, stopped at every place it can be.

`Host` is the outside of `scripts/instance/share.py`: the servers' books, what runs with which
environment, and the files. At each call it looks whether everything that runs can still log in."""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from scripts.instance import files, queue, share
from scripts.instance.docker import StepError
from scripts.instance.record import Installation, RefusedError
from scripts.secret_delivery import dotenv

ROOTS = {"POSTGRES_PASSWORD": "the-server's", "RUSTFS_ROOT_PASSWORD": "the-store's"}
SERVICES = {"nora": "MAIN", "public-door": "DOOR", "discord-bridge": "DISCORD_BRIDGE",
            "telegram-bridge": "TELEGRAM_BRIDGE"}
WITH_FILES = ("nora", "public-door")
RELEASE = type("Release", (), {"image": "image", "model": {"services": {
    "nora": "${NORA_FILES_USER}", "redis": {"image": "redis"}}}})()


class KilledError(BaseException):
    """No more of the program after this one: not its way back either."""


class Host:
    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch, *, media: bool,
                 releases: bool = False) -> None:
        self.home = Installation(
            root=root, project="nora", compose=root / "compose", control=root / "control",
            manifest={"version": "v1"} if releases else None)
        (root / "config.toml").write_text(
            f"[media.rustfs]\nenabled = {str(media).lower()}\n")
        (root / ".env").write_text("MINE='kept as it is'\n")
        self.roles = {"nora": ROOTS["POSTGRES_PASSWORD"], "monitor": "of-monitor"}
        self.owner, self.users = "nora", {"root": ROOTS["RUSTFS_ROOT_PASSWORD"]}
        self.buckets: set[str] = set()
        if media:
            self.buckets.add("nora-media")
        self.configured, self.connections, self.redis_shared = "", "100", False
        self.running = {name: self._environment(name, {}) for name in SERVICES}
        self.calls: list[str] = []
        self.kill_at, self.fail, self.dead, self.made = 0, "", False, 0
        self._patch(monkeypatch)
        self.first = self.state()

    # --- what is true ---

    def state(self) -> dict[str, Any]:
        """All of the host but passwords' digits and what is only noted."""
        return copy.deepcopy({
            "env": (self.home.root / ".env").read_text() if (self.home.root / ".env").exists()
            else None, "roles": set(self.roles), "owner": self.owner, "users": set(self.users),
            "buckets": self.buckets, "configured": self.configured,
            "connections": self.connections, "redis": self.redis_shared,
            "running": self.running, "note": share.note(self.home).exists()})

    def _environment(self, service: str, given: dict[str, str]) -> dict[str, str]:
        made = {"DATABASE_URL": given.get(f"NORA_{SERVICES[service]}_DATABASE_URL") or
                f"postgresql+asyncpg://nora:{ROOTS['POSTGRES_PASSWORD']}@db/nora"}
        if service in WITH_FILES:
            made |= {"RUSTFS_ROOT_USER": given.get("NORA_FILES_USER") or "root",
                     "RUSTFS_ROOT_PASSWORD": given.get("NORA_FILES_PASSWORD")
                     or ROOTS["RUSTFS_ROOT_PASSWORD"]}
        return made

    def look(self) -> None:
        """Whoever runs logs in with what it was started with, whenever it has to do so anew."""
        for service, environment in self.running.items():
            login, password = share.login_of(environment["DATABASE_URL"])
            assert self.roles.get(login) == password, f"{service} is shut out of PostgreSQL"
            if service in WITH_FILES:
                assert self.users.get(environment["RUSTFS_ROOT_USER"]) == environment[
                    "RUSTFS_ROOT_PASSWORD"], f"{service} is shut out of the object store"

    def call(self, name: str) -> None:
        if self.dead:
            raise KilledError
        self.calls.append(name)
        self.look()
        if self.kill_at == len(self.calls):
            self.dead = True
            raise KilledError
        if self.fail and self.fail in name:
            self.fail = ""
            raise StepError(f"{name} failed")

    def again(self, *, kill_at: int = 0, fail: str = "") -> None:
        self.calls, self.kill_at, self.fail, self.dead = [], kill_at, fail, False

    # --- what the program may do ---

    def restart(self) -> None:
        given = dotenv(self.home.root / ".env")
        if owner := given.get("NORA_OWNER_DATABASE_URL"):
            self.call("migrate as the owner")
            login, password = share.login_of(owner)
            assert self.roles[login] == password and self.owner == login
        for service in SERVICES:
            self.call(f"replace {service}")
            self.running[service] = self._environment(service, given)

    def _patch(self, monkeypatch: pytest.MonkeyPatch) -> None:
        host = self

        class Postgres:
            superuser = "nora"

            def __init__(self, home: Installation) -> None:
                self.container = "db"

            def address(self, _database: str) -> str:
                return ""

            def close_all(self) -> None:
                host.call("close the databases")

            def opens(self, login: str, password: str, _database: str) -> bool:
                host.call("try a login")
                return host.roles.get(login) == password

            def run(self, sql: str, **_: Any) -> str:
                return host.sql(sql)

        class Objects:
            def __init__(self, home: Installation) -> None: ...

            def there(self, bucket: str) -> bool:
                return bucket in host.buckets

            def make(self, bucket: str, user: str, password: str) -> None:
                host.call("make the bucket")
                host.buckets.add(bucket)
                host.call("make its user")
                host.users[user] = password

            def opens(self, user: str, password: str, _bucket: str) -> bool:
                return host.users.get(user) == password

            def remove_user(self, user: str) -> None:
                host.call("remove its user")
                host.users.pop(user, None)

            def remove_if_empty(self, bucket: str) -> None:
                host.call("remove the bucket")
                host.buckets.discard(bucket)

        class Queue:
            container = "redis"

            def __init__(self, home: Installation) -> None: ...

            def shared(self) -> bool:
                return host.redis_shared

        monkeypatch.setattr(share, "Postgres", Postgres)
        monkeypatch.setattr(share, "Objects", Objects)
        monkeypatch.setattr(queue, "Queue", Queue)
        monkeypatch.setattr(queue, "write_gather", lambda _home: None)
        monkeypatch.setattr(queue, "shared_part", lambda _home, _redis: {
            "services": {"redis": {"entrypoint": ["sh", "-c", "start"]}}})
        monkeypatch.setattr(share, "docker", self.docker)
        monkeypatch.setattr(share, "inspect", self.inspect)
        monkeypatch.setattr(share, "named", lambda *_: [])
        monkeypatch.setattr(share, "labelled", lambda *_: [*self.running, "db", "rustfs"])
        monkeypatch.setattr(share, "server", lambda _project, service: service if service in (
            *self.running, "db", "rustfs", "redis") else None)
        monkeypatch.setattr(share, "nora_at_database", self.make_logins)
        monkeypatch.setattr(share.time, "sleep", lambda _seconds: None)
        monkeypatch.setattr(share.time, "monotonic", lambda: 0.0)
        for name in ("replace", "unlink"):
            real = getattr(Path, name)

            def step(path: Path, *more: Any, _real: Any = real, _name: str = name,
                     **named: Any) -> Any:
                if path.is_relative_to(self.home.root):
                    self.call(f"{_name} {path.name}")
                return _real(path, *more, **named)
            monkeypatch.setattr(Path, name, step)

    def sql(self, sql: str) -> str:
        if "SELECT setting FROM pg_settings" in sql:
            return self.configured
        if "boot_val" in sql:
            return "100"
        if sql.startswith("SELECT current_setting('max_connections')"):
            return self.connections
        if "SELECT count(*) FROM pg_roles" in sql:
            return str(int("nora_main" in self.roles))
        self.call(sql.split("\n")[0][:60] or "sql")
        if found := re.search(r"ALTER SYSTEM SET max_connections = (\d+)", sql):
            self.configured = found[1]
        elif "RESET max_connections" in sql:
            self.configured = ""
        elif found := re.search(r"DROP ROLE \"(\w+)\"", sql):
            assert self.owner != found[1], "the schema's owner would take the tables with it"
            self.roles.pop(found[1], None)
        elif "ALTER SCHEMA public OWNER TO" in sql:
            self.owner = re.search(r"to_regrole\('(\w+)'\)", sql)[1]  # type: ignore[index]
        elif "CREATE ROLE nora_owner" in sql:
            self.made += 1
            self.roles["nora_owner"] = f"made-{self.made}"
        return ""

    def make_logins(self, *_: Any, **__: Any) -> str:
        self.call("make the logins")
        self.made += 1
        lines = []
        for process in share.PROCESSES:
            self.roles[f"nora_{process}"] = f"made-{self.made}"
            lines.append(f'NORA_{process.upper()}_DATABASE_URL = "postgresql+asyncpg://nora_'
                         f'{process}:made-{self.made}@db:5432/nora"')
        return "\n".join(lines)

    def docker(self, *words: str, step: str, env: Any = None, **_: Any) -> str:
        if "printenv" in words:
            return ROOTS[words[-1]] + "\n"
        self.call(step)
        if "config" in words:
            env = {**dotenv(self.home.root / ".env"), **env}
            return json.dumps({"services": {name: {"environment": self._environment(name, env)}
                                            for name in SERVICES}})
        if "gather again" in " ".join(words):
            return "OK\n"
        if words[0] == "restart":
            self.connections = self.configured or "100"
        if words[-1] == "redis" and "up" in words:
            self.redis_shared = any("compose.json" in word for word in words)
        return "tried"

    def inspect(self, _kind: str, *names: str) -> list[dict[str, Any]]:
        return [{"Name": f"/{name}", "State": {"Running": True, "Health": {"Status": "healthy"}},
                 "NetworkSettings": {"Networks": {"nora": {}}},
                 "Config": {"Image": "redis", "Labels": {"com.docker.compose.service": name},
                            "Env": [f"{key}={value}" for key, value in
                                    self.running.get(name, ROOTS).items()]}} for name in names]


@pytest.fixture(params=[False, True], ids=["without files", "with files"])
def host(request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Host:
    # The owner's new password is the fake server's own count, which no reader can guess.
    made = Host(tmp_path, monkeypatch, media=request.param)
    monkeypatch.setattr(share, "new_password", lambda: f"made-{made.made + 1}")
    monkeypatch.setattr(share, "checked_with", lambda password: password)
    return made


def _open(host: Host) -> None:
    share.share(host.home, RELEASE, host.restart)


def _is_open(host: Host) -> None:
    host.look()
    assert share.shared(host.home) and host.redis_shared and host.connections == "360"
    assert host.owner == "nora_owner"
    text = json.dumps(host.running)
    assert not [root for root in ROOTS.values() if root in text]
    assert "MINE='kept as it is'" in (host.home.root / ".env").read_text()


def _is_as_before(host: Host) -> None:
    host.look()
    assert host.state() == host.first


def _places(host: Host) -> Iterator[int]:
    """Every place a run can be killed at: before each thing it does outside itself."""
    host.again()
    _open(host)
    many = len(host.calls)
    assert many > 30
    share.undo(host.home, host.restart)
    _is_as_before(host)
    yield from range(1, many + 1)


def _killed(host: Host, at: int, act: Callable[[Host], None] = _open) -> bool:
    host.again(kill_at=at)
    try:
        act(host)
    except KilledError:
        return True
    return False


#: One of each kind of thing that can go wrong later, in the order they come.
LATER = ("make the logins", "try a login", "read the first agent's settings",
         "try the new start of Redis", "restart PostgreSQL", "start Redis anew", "replace .env",
         "migrate as the owner", "replace public-door")


def test_it_opens_the_servers_and_leaves_nothing_with_their_own_passwords(host):
    _open(host)
    _is_open(host)
    host.again()
    share.undo(host.home, host.restart)
    _is_as_before(host)


@pytest.mark.parametrize("fails", LATER)
def test_whatever_fails_the_first_agent_is_as_it_was_and_only_disturbed_if_it_was(host, fails):
    host.again(fail=fails)
    with pytest.raises(StepError, match="is as it was before"):
        _open(host)
    assert host.fail == "", "nothing failed"
    _is_as_before(host)
    if LATER.index(fails) < LATER.index("restart PostgreSQL"):
        assert not [one for one in host.calls if one.startswith(("replace nora", "restart Post"))]


def test_killed_anywhere_it_goes_on_and_ends_open(host):
    for at in _places(host):
        assert _killed(host, at)
        host.again()
        _open(host)
        _is_open(host)
        share.undo(host.home, host.restart)
        _is_as_before(host)


def test_killed_anywhere_and_begun_anew_with_a_later_step_failing_it_is_as_it_was(host):
    for at in _places(host):
        for fails in LATER:
            assert _killed(host, at)
            host.again(fail=fails)
            with pytest.raises(StepError):
                _open(host)
            if share.note(host.home).exists():  # it was the way back itself that failed
                host.again()
                share.undo(host.home, host.restart)
            _is_as_before(host)


def test_killed_anywhere_on_its_way_back_it_goes_on_with_it(host):
    for at in range(1, 200):
        host.again()
        _open(host)
        if not _killed(host, at, lambda one: share.undo(one.home, one.restart)):
            break
        host.again()
        share.undo(host.home, host.restart)
        _is_as_before(host)
    assert at > 20
    _is_as_before(host)


def test_logins_that_the_operator_made_are_used_and_stay(host):
    host.make_logins()
    given = {f"NORA_{name}_DATABASE_URL": f"postgresql+asyncpg://nora_{name.lower()}:made-1@db/nora"
             for name in SERVICES.values()}
    given |= {f"NORA_{name}_DATABASE_URL": f"postgresql+asyncpg://nora_{name.lower()}:made-1@db/n"
              for name in share._PROCESSES.values()}
    env = host.home.root / ".env"
    env.write_text("".join(f"{name}={value}\n" for name, value in given.items()))
    host.restart()
    first = host.state()
    host.again()
    _open(host)
    host.look()
    assert host.roles["nora_main"] == "made-1"
    share.undo(host.home, host.restart)
    assert host.state() == first


def test_a_process_that_would_keep_a_servers_password_is_named_before_anything_stops(host):
    host.running["exporter"] = {"DATABASE_URL": f"postgresql://nora:{ROOTS['POSTGRES_PASSWORD']}@db"}
    first = host.state()
    with pytest.raises(StepError, match="exporter holds a server's own password"):
        _open(host)
    assert host.state() == first
    assert not [one for one in host.calls if one.startswith(("replace nora", "restart Post"))]


def test_a_release_that_cannot_close_the_first_agent_off_is_refused_before_anything(host):
    older = type("Release", (), {"model": {"services": {}}})()
    with pytest.raises(RefusedError, match="newer"):
        share.share(host.home, older, host.restart)
    assert host.calls == []
    _is_as_before(host)


def test_lines_that_would_not_be_read_back_never_take_the_files_place(host, monkeypatch):
    monkeypatch.setattr(share, "_BEGIN", "# mark\nMINE=other")
    with pytest.raises(StepError, match="would not say what it should"):
        _open(host)
    _is_as_before(host)
    assert sorted(path.name for path in host.home.root.iterdir()) == [
        ".env", "config.toml", "instances"]


def test_the_servers_own_name_for_the_bucket_is_the_settings_word(host):
    assert files.toml(host.home.root / "config.toml")["media"]["rustfs"].get("bucket") is None
    _open(host)
    assert "nora-media" in host.users
